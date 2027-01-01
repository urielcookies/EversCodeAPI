"""File handling, live events and session removal for EversPass."""

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageOps
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from apps.everspass.models import Photo, PhotoSession
from core import storage
from core.config import settings

logger = logging.getLogger("everspass")

CHANNEL = "everspass_updates"
THUMB_SIZES = (420, 800, 1200)
# Formats Pillow can resize. Others are shown as the original file
THUMB_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/gif": "GIF", "image/webp": "WEBP"}
ORIENTATION_TAG = 0x0112
HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"}

RAW_TYPE = "image/x-raw"
# Most RAW photos start like any TIFF file, so their name has to say it too
RAW_STARTS = (b"II*\x00", b"MM\x00*", b"IIU\x00", b"IIRO", b"IIRS", b"MMOR", b"FUJIFILMCCD-RAW")
RAW_NAMES = (".dng", ".cr2", ".nef", ".nrw", ".arw", ".sr2", ".raf", ".rw2", ".orf", ".pef", ".srw", ".3fr", ".iiq")


def session_topic(session_id: str) -> str:
    return f"session:{session_id}"


def device_topic(device_id: str) -> str:
    return f"device:{device_id}"


def sniff_type(head: bytes, filename: str = "") -> str | None:
    """The accepted type of a file, read from its first bytes. Browsers often send none for HEIC."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "video/x-msvideo"
    if head.startswith(RAW_STARTS) and filename.lower().endswith(RAW_NAMES):
        return RAW_TYPE
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in HEIC_BRANDS:
            return "image/heic"
        if brand == b"crx ":
            return RAW_TYPE
        if brand == b"qt  ":
            return "video/quicktime"
        if brand not in (b"avif", b"avis"):
            return "video/mp4"
    return None


def public_url(key: str) -> str:
    return f"{settings.EVERSPASS_R2_PUBLIC_URL.rstrip('/')}/{key}"


def photo_keys(photo: Photo) -> list[str]:
    keys = [photo.file_key, photo.thumb_420_key, photo.thumb_800_key, photo.thumb_1200_key, photo.poster_key]
    return [key for key in keys if key]


def _make_thumbnails(path: str, content_type: str, folder: str) -> dict[int, str]:
    """Fit inside each square box without cropping or enlarging."""
    image_format = THUMB_FORMATS[content_type]
    thumbnails: dict[int, str] = {}
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source)
            if image_format == "JPEG" and image.mode != "RGB":
                image = image.convert("RGB")
            for size in THUMB_SIZES:
                copy = image.copy()
                copy.thumbnail((size, size), Image.Resampling.LANCZOS)
                target = os.path.join(folder, f"thumb_{size}")
                copy.save(target, format=image_format)
                thumbnails[size] = target
    except Exception:
        logger.warning("Could not make thumbnails, the original will be shown", exc_info=True)
        return {}
    return thumbnails


def _measure(path: str) -> tuple[int, int] | None:
    """Width and height as shown on screen. Phones often save photos sideways, with a note to turn them."""
    try:
        with Image.open(path) as image:
            width, height = image.size
            is_sideways = image.getexif().get(ORIENTATION_TAG, 1) >= 5
    except Exception:
        logger.warning("Could not measure a photo", exc_info=True)
        return None
    return (height, width) if is_sideways else (width, height)


def _make_raw_preview(path: str, folder: str) -> str | None:
    """The picture the camera put inside a RAW photo, since browsers can't show the photo itself."""
    target = os.path.join(folder, "preview.jpg")
    try:
        subprocess.run(
            [sys.executable, "-m", "apps.everspass.raw_preview", path, target],
            check=True, capture_output=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("Could not read the preview of a RAW photo", exc_info=True)
        return None
    return target


def _make_poster(path: str, folder: str) -> str | None:
    target = os.path.join(folder, "poster.jpg")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", path, "-ss", "1", "-vframes", "1", target],
            check=True, capture_output=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("Could not make a video poster", exc_info=True)
        return None
    # ffmpeg succeeds without writing anything when the video is shorter than the seek
    return target if os.path.exists(target) else None


def _save_to_disk(source, path: str) -> None:
    source.seek(0)
    with open(path, "wb") as target:
        shutil.copyfileobj(source, target)


async def _upload(path: str, key: str, content_type: str) -> None:
    client = storage.get_r2_client()
    await asyncio.to_thread(
        client.upload_file, path, settings.EVERSPASS_R2_BUCKET_NAME, key, ExtraArgs={"ContentType": content_type}
    )


async def store_media(
    source, filename: str, content_type: str, session_id: str
) -> tuple[dict[str, str], tuple[int, int] | None]:
    """Upload a file with its thumbnails or poster. Returns the Photo key columns, and the width and height."""
    prefix = "development/" if settings.ENV == "development" else ""
    # The random part keeps links unguessable
    base = f"{prefix}everspass/{session_id}/{secrets.token_urlsafe(18)}"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename)[-100:]
    uploaded: list[str] = []

    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "original")
        await asyncio.to_thread(_save_to_disk, source, path)

        size_on_screen = None
        files = [("file_key", path, f"{base}/{safe_name}", content_type)]
        if content_type in THUMB_FORMATS:
            size_on_screen = await asyncio.to_thread(_measure, path)
            thumbnails = await asyncio.to_thread(_make_thumbnails, path, content_type, folder)
            for size, thumb_path in thumbnails.items():
                files.append((f"thumb_{size}_key", thumb_path, f"{base}/{size}_{safe_name}", content_type))
        elif content_type == RAW_TYPE:
            preview = await asyncio.to_thread(_make_raw_preview, path, folder)
            if preview:
                size_on_screen = await asyncio.to_thread(_measure, preview)
                thumbnails = await asyncio.to_thread(_make_thumbnails, preview, "image/jpeg", folder)
                for size, thumb_path in thumbnails.items():
                    files.append((f"thumb_{size}_key", thumb_path, f"{base}/{size}_{safe_name}.jpg", "image/jpeg"))
        elif content_type.startswith("video/"):
            poster = await asyncio.to_thread(_make_poster, path, folder)
            if poster:
                size_on_screen = await asyncio.to_thread(_measure, poster)
                files.append(("poster_key", poster, f"{base}/poster.jpg", "image/jpeg"))

        keys: dict[str, str] = {}
        try:
            for column, file_path, key, file_type in files:
                await _upload(file_path, key, file_type)
                uploaded.append(key)
                keys[column] = key
        except Exception:
            await storage.delete_files(settings.EVERSPASS_R2_BUCKET_NAME, uploaded)
            raise
    return keys, size_on_screen


async def notify(db: AsyncSession, topics: list[str], collection: str, action: str, record: dict) -> None:
    """Queue a live event. Postgres sends it only when the transaction commits."""
    payload = json.dumps({"topics": topics, "collection": collection, "action": action, "record": record})
    await db.execute(select(func.pg_notify(CHANNEL, payload)))


async def notify_photo(db: AsyncSession, action: str, photo_id: str, session_id: str, filename: str) -> None:
    # A Postgres notification holds under 8000 bytes, so long names are cut
    record = {"id": photo_id, "session_id": session_id, "originalFilename": filename[:200]}
    await notify(db, [session_topic(session_id)], "photos", action, record)


async def notify_session(db: AsyncSession, action: str, session_id: str, device_id: str) -> None:
    # Sent apart, so people with an album's link never learn whose it is, nor its owner's topic any album IDs
    await notify(db, [session_topic(session_id)], "sessions", action, {"id": session_id})
    await notify(db, [device_topic(device_id)], "sessions", action, {})


async def remember_email(db: AsyncSession, account_id: str | None, email: str | None) -> None:
    """Keeps an account's address with its albums, also when it changed since they were made."""
    if not account_id or not email:
        return
    await db.execute(
        update(PhotoSession).where(PhotoSession.device_id == account_id, PhotoSession.owner_email.is_distinct_from(email))
        .values(owner_email=email, updated_at=PhotoSession.updated_at)
    )
    await db.commit()


async def remove_session(db: AsyncSession, session_id: str, device_id: str) -> None:
    """Delete a session, its photos and their files. Files go first, so a failure can be retried."""
    photos = (await db.execute(select(Photo).where(Photo.session_id == session_id))).scalars().all()
    keys = [key for photo in photos for key in photo_keys(photo)]
    if keys:
        await storage.delete_files(settings.EVERSPASS_R2_BUCKET_NAME, keys)
    await db.execute(delete(PhotoSession).where(PhotoSession.id == session_id))
    await notify_session(db, "delete", session_id, device_id)
    await db.commit()
