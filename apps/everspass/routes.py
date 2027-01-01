"""
EversPass API. Same paths and response shapes as the old Flask routes.

auth.py says who may do what. Anyone who knows an album's ID can view it.
"""

import logging
import math
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import Select, and_, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.everspass import auth, services
from apps.everspass.auth import ACCOUNT_PREFIX, Access, Caller, get_caller
from apps.everspass.models import Photo, PhotoSession, utcnow
from core import storage
from core.config import settings
from core.database import get_db
from core.realtime import realtime

logger = logging.getLogger("everspass")

router = APIRouter()

SESSION_HOURS = 24
ROLES = ("viewer", "editor", "owner")
MAX_PAGE_SIZE = 500
MAX_TEXT_LENGTH = 200
MAX_PINNED = 3
LANGUAGES = ("en", "es")


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _forbidden() -> JSONResponse:
    return _error("You don't have access to do that.", 403)


def _storage_limit(owner_id: str) -> int:
    """People with an account get more than guests."""
    if owner_id.startswith(ACCOUNT_PREFIX):
        return settings.EVERSPASS_ACCOUNT_QUOTA_BYTES
    return settings.EVERSPASS_FREE_TIER_QUOTA_BYTES


def _session_dict(session: PhotoSession, caller: Caller) -> dict:
    access = caller.proven_access(session)
    is_old = auth.is_old(session)
    return {
        "id": session.id,
        "created": _iso(session.created_at),
        "updated": _iso(session.updated_at),
        "device_id": session.device_id if is_old or access == Access.SELF else None,
        "name": session.name,
        # The format the website already receives
        "expires_at": _iso(session.expires_at).replace("T", " "),
        "total_photos": session.total_photos,
        "total_photos_bytes": session.total_photos_bytes,
        # Empty for an old album that was opened without a key: its link says what it allows
        "access": None if is_old and access == Access.VIEWER else min(access, Access.OWNER).name,
        "is_mine": access == Access.SELF,
        "editor_key": session.editor_key if is_old or access >= Access.EDITOR else None,
        "owner_key": session.owner_key if is_old or access >= Access.OWNER else None,
    }


def _photo_dict(photo: Photo) -> dict:
    original = services.public_url(photo.file_key)

    def thumbnail(key: str | None) -> str:
        return services.public_url(key) if key else original

    return {
        "id": photo.id,
        "media_type": photo.media_type,
        "image_url": original,
        "thumbnail_420_url": thumbnail(photo.thumb_420_key),
        "thumbnail_800_url": thumbnail(photo.thumb_800_key),
        "thumbnail_1200_url": thumbnail(photo.thumb_1200_key),
        "likes": photo.likes,
        "created": _iso(photo.created_at),
        "session_id": photo.session_id,
        "originalFilename": photo.original_filename,
        "size": photo.size,
        "width": photo.width,
        "height": photo.height,
        "video_thumbnail_url": services.public_url(photo.poster_key) if photo.poster_key else None,
    }


@router.post("/create-session")
async def create_session(request: Request, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)):
    data = await _json_body(request)
    device_id = caller.owner_id or (data.get("device_id") if auth.ACCEPT_OLD_ACCESS else None)
    name = data.get("name")

    if not device_id or not name:
        return _error("Missing device_id or name", 400)
    if not all(isinstance(value, str) and len(value) <= MAX_TEXT_LENGTH for value in (device_id, name)):
        return _error("device_id and name must be text of at most 200 characters", 400)

    language = data.get("language")
    session = PhotoSession(
        device_id=device_id,
        name=name,
        language=language if language in LANGUAGES else None,
        expires_at=utcnow() + timedelta(hours=SESSION_HOURS),
        is_protected=caller.owner_id is not None,
        owner_email=caller.email,
    )
    db.add(session)
    await db.flush()
    await services.notify_session(db, "create", session.id, device_id)
    await db.commit()

    record = _session_dict(session, caller)
    record.pop("total_photos")
    return record


@router.get("/load-session")
async def load_session(
    deviceId: str = "",
    page: int = 1,
    per_page: int = 10,
    caller: Caller = Depends(get_caller),
    db: AsyncSession = Depends(get_db),
):
    owned = []
    if caller.owner_id:
        owned.append(PhotoSession.device_id == caller.owner_id)
    await services.remember_email(db, caller.account_id, caller.email)
    if deviceId and auth.ACCEPT_OLD_ACCESS:
        owned.append(and_(PhotoSession.device_id == deviceId, PhotoSession.is_protected.is_(False)))
    if not owned:
        return _error("The 'deviceId' query parameter is required.", 400)

    page = max(page, 1)
    per_page = min(max(per_page, 1), MAX_PAGE_SIZE)
    active = (or_(*owned), PhotoSession.expires_at > utcnow())

    total = await db.scalar(select(func.count()).select_from(PhotoSession).where(*active))
    rows = await db.execute(
        select(PhotoSession).where(*active)
        .order_by(PhotoSession.created_at, PhotoSession.id)
        .offset((page - 1) * per_page).limit(per_page)
    )
    return {
        "page": page,
        "per_page": per_page,
        "total_pages": math.ceil(total / per_page),
        "total_items": total,
        "items": [_session_dict(session, caller) for session in rows.scalars()],
    }


@router.post("/move-sessions")
async def move_sessions(request: Request, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)):
    """Give a guest's sessions to the account they logged in to. Safe to repeat."""
    data = await _json_body(request)
    old_id = data.get("from_device_id") if auth.ACCEPT_OLD_ACCESS else None
    account_id = caller.account_id or (data.get("to_device_id") if auth.ACCEPT_OLD_ACCESS else None)

    if not all(
        value is None or (isinstance(value, str) and 0 < len(value) <= MAX_TEXT_LENGTH) for value in (old_id, account_id)
    ):
        return _error("from_device_id and to_device_id must be text", 400)
    if not account_id or not (caller.guest_id or old_id):
        return _error("A guest and an account are required", 400)
    if (old_id or "").startswith(ACCOUNT_PREFIX) or not account_id.startswith(ACCOUNT_PREFIX):
        return _error("Sessions can only move from a guest to an account", 400)

    # A proven guest's key only counts for someone who is logged in
    sources = [PhotoSession.device_id == caller.guest_id] if caller.guest_id and caller.account_id else []
    if old_id:
        sources.append(and_(PhotoSession.device_id == old_id, PhotoSession.is_protected.is_(False)))
    if not sources:
        return _error("Unauthorized", 401)

    moved = (await db.scalars(
        update(PhotoSession).where(or_(*sources), PhotoSession.expires_at > utcnow())
        .values(device_id=account_id)
        .returning(PhotoSession.id)
    )).all()
    for session_id in moved:
        await services.notify_session(db, "update", session_id, account_id)
    await services.remember_email(db, caller.account_id, caller.email)
    await db.commit()
    return {"moved": len(moved)}


@router.post("/photosession/{session_id}/keep")
async def keep_session(session_id: str, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)):
    """Gives an album another 24 hours from now. Only for the account that it belongs to."""
    session = await db.get(PhotoSession, session_id)
    if not session:
        return _error("Session not found.", 404)
    if not caller.account_id or session.device_id != caller.account_id:
        return _forbidden()

    # Checked again here, because the cleanup may be deleting it right now
    expires_at = await db.scalar(
        update(PhotoSession).where(PhotoSession.id == session_id, PhotoSession.expires_at > utcnow())
        .values(expires_at=func.greatest(PhotoSession.expires_at, utcnow() + timedelta(hours=SESSION_HOURS)))
        .returning(PhotoSession.expires_at)
    )
    if not expires_at:
        return _error("Session not found.", 404)
    await services.notify_session(db, "update", session_id, caller.account_id)
    await db.commit()
    return {"expires_at": _iso(expires_at).replace("T", " ")}


@router.delete("/delete-session/{session_id}")
async def delete_session(session_id: str, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)):
    session = await db.get(PhotoSession, session_id)
    if not session:
        return _error("Session not found.", 404)
    if not caller.can(Access.SELF, session):
        return _forbidden()

    await services.remove_session(db, session.id, session.device_id)
    return {"message": f"Session with ID '{session_id}' deleted successfully (associated photos automatically removed)."}


@router.get("/check-deviceid-exists/{device_id}")
async def check_device_id_exists(device_id: str, db: AsyncSession = Depends(get_db)):
    found = auth.ACCEPT_OLD_ACCESS and await db.scalar(
        select(exists().where(PhotoSession.device_id == device_id, PhotoSession.is_protected.is_(False)))
    )
    return {"exists": found, "device_id": device_id}


@router.get("/find-session/{session_id}")
async def find_session(session_id: str, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)):
    session = await db.get(PhotoSession, session_id)
    if not session:
        return {"exists": False, "session_id": session_id}
    return {"exists": True, "record": _session_dict(session, caller)}


@router.get("/check-photosession-exists/{session_id}")
async def check_photos_for_session(session_id: str, db: AsyncSession = Depends(get_db)):
    found = await db.scalar(select(exists().where(Photo.session_id == session_id)))
    return {"exists": found, "session_id": session_id}


def _pinned_photos(session_id: str) -> Select:
    """The first one pinned goes first."""
    return (
        select(Photo).where(Photo.session_id == session_id, Photo.pinned_at.is_not(None))
        .order_by(Photo.pinned_at, Photo.id)
    )


@router.get("/photosession/{session_id}/photos")
async def get_session_photos(session_id: str, page: int = 1, perPage: int = 50, db: AsyncSession = Depends(get_db)):
    session = await db.get(PhotoSession, session_id)
    if not session:
        return _error("Session or associated device not found.", 404)

    page = max(page, 1)
    per_page = min(max(perPage, 1), MAX_PAGE_SIZE)
    device_total = await db.scalar(
        select(func.coalesce(func.sum(PhotoSession.total_photos_bytes), 0))
        .where(PhotoSession.device_id == session.device_id)
    )
    total = await db.scalar(select(func.count()).select_from(Photo).where(Photo.session_id == session_id))
    rows = await db.execute(
        select(Photo).where(Photo.session_id == session_id)
        .order_by(Photo.created_at.desc(), Photo.id)
        .offset((page - 1) * per_page).limit(per_page)
    )
    photos = rows.scalars().all()
    pinned = await db.scalars(_pinned_photos(session_id))
    return {
        "page": page,
        "perPage": per_page,
        "totalPages": math.ceil(total / per_page),
        "totalItems": total,
        "items": [_photo_dict(photo) for photo in photos],
        # On every page, since they can be older than the photos on it
        "pinned": [_photo_dict(photo) for photo in pinned],
        "sessionSize": sum(photo.size for photo in photos),
        "totalDeviceSessionsSize": int(device_total),
        "storageLimit": _storage_limit(session.device_id),
        "deviceId": session.device_id if auth.is_old(session) else None,
    }


@router.post("/upload-photos/{session_id}")
async def upload_photos(
    session_id: str,
    image: list[UploadFile] = File(default=[]),
    caller: Caller = Depends(get_caller),
    db: AsyncSession = Depends(get_db),
):
    files = [file for file in image if file.filename]
    if not files:
        return _error("No valid image files provided.", 400)

    session = await db.get(PhotoSession, session_id)
    if not session:
        return _error("Could not verify storage quota: session not found", 500)
    if not caller.can(Access.EDITOR, session):
        return _forbidden()
    device_id = session.device_id

    quota = _storage_limit(device_id)
    used = int(await db.scalar(
        select(func.coalesce(func.sum(PhotoSession.total_photos_bytes), 0)).where(PhotoSession.device_id == device_id)
    ))

    successful: list[dict] = []
    failed: list[dict] = []
    skipped: list[dict] = []

    # One commit and one live event per file, so the upload progress bar moves
    for file in files:
        filename = file.filename
        size = file.size or 0

        if used + size > quota:
            failed.append({
                "filename": filename,
                "error": "Storage quota exceeded",
                "quota_bytes": quota,
                "used_bytes": used,
                "file_size_bytes": size,
            })
            continue

        keys: dict[str, str] = {}
        try:
            existing = await db.scalar(
                select(Photo.id).where(Photo.session_id == session_id, Photo.original_filename == filename)
            )
            if existing:
                skipped.append({"filename": filename, "reason": "File already exists for this session.", "record_id": existing})
                continue

            content_type = services.sniff_type(await file.read(32), filename or "")
            if not content_type:
                failed.append({"filename": filename, "error": "Unsupported file type"})
                continue

            keys, size_on_screen = await services.store_media(file.file, filename, content_type, session_id)
            width, height = size_on_screen or (None, None)
            photo = Photo(
                session_id=session_id,
                original_filename=filename,
                size=size,
                media_type="video" if content_type.startswith("video/") else "photo",
                width=width,
                height=height,
                **keys,
            )
            db.add(photo)
            await db.flush()
            await db.execute(
                update(PhotoSession).where(PhotoSession.id == session_id).values(
                    total_photos=PhotoSession.total_photos + 1,
                    total_photos_bytes=PhotoSession.total_photos_bytes + size,
                    quota_bytes_used=PhotoSession.quota_bytes_used + size,
                )
            )
            record = {"id": photo.id, "session_id": session_id, "originalFilename": filename,
                      "size": size, "media_type": photo.media_type, "likes": 0}
            await services.notify_photo(db, "create", photo.id, session_id, filename)
            await services.notify_session(db, "update", session_id, device_id)
            await db.commit()
        except Exception as error:
            await db.rollback()
            if keys:
                await storage.delete_files(settings.EVERSPASS_R2_BUCKET_NAME, list(keys.values()))
            if isinstance(error, IntegrityError):
                skipped.append({"filename": filename, "reason": "File already exists for this session."})
                continue
            logger.exception("Upload failed in session %s", session_id)
            failed.append({"filename": filename, "error": "Unexpected error while uploading"})
            continue

        used += size
        kilobytes = round(size / 1024, 2)
        megabytes = round(kilobytes / 1024, 2)
        successful.append({
            "filename": filename,
            "record_id": record["id"],
            "record_data": record,
            "size": {"bytes": size, "kilobytes": kilobytes, "megabytes": megabytes,
                     "gigabytes": round(megabytes / 1024, 2)},
        })

    if not successful and not failed:
        message, status = "All files already existed and were skipped.", 200
    elif not successful:
        message, status = "All *attempted* file uploads failed.", 500
    elif failed or skipped:
        message = (f"Batch upload completed with {len(successful)} successful, "
                   f"{len(failed)} failed, and {len(skipped)} skipped files.")
        status = 207
    else:
        message, status = f"All {len(successful)} files uploaded successfully.", 201

    return JSONResponse(status_code=status, content={
        "message": message,
        "total_files_processed": len(files),
        "successful_uploads_count": len(successful),
        "successful_uploads": successful,
        "failed_uploads_count": len(failed),
        "failed_uploads": failed,
        "skipped_uploads_count": len(skipped),
        "skipped_uploads": skipped,
    })


@router.delete("/delete-photo/{photo_id}")
async def delete_photo(photo_id: str, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)):
    photo = await db.get(Photo, photo_id)
    if not photo:
        return _error("Photo not found.", 404)

    session = await db.get(PhotoSession, photo.session_id)
    if not caller.can(Access.EDITOR, session):
        return _forbidden()

    await storage.delete_files(settings.EVERSPASS_R2_BUCKET_NAME, services.photo_keys(photo))
    await db.delete(photo)
    await db.execute(
        update(PhotoSession).where(PhotoSession.id == photo.session_id).values(
            total_photos=func.greatest(PhotoSession.total_photos - 1, 0),
            total_photos_bytes=func.greatest(PhotoSession.total_photos_bytes - photo.size, 0),
        )
    )
    await services.notify_photo(db, "delete", photo.id, photo.session_id, photo.original_filename)
    await services.notify_session(db, "update", session.id, session.device_id)
    await db.commit()
    return {"message": f"Photo with ID '{photo_id}' deleted successfully."}


@router.post("/toggle-like/{photo_id}")
async def toggle_like(photo_id: str, request: Request, db: AsyncSession = Depends(get_db)):
    action = (await _json_body(request)).get("action")
    if action not in ("like", "unlike"):
        return _error("Action must be 'like' or 'unlike'.", 400)

    change = 1 if action == "like" else -1
    result = await db.execute(
        update(Photo).where(Photo.id == photo_id)
        .values(likes=func.greatest(Photo.likes + change, 0))
        .returning(Photo.likes, Photo.session_id, Photo.original_filename)
    )
    row = result.first()
    if not row:
        return _error("Photo not found.", 404)

    await services.notify_photo(db, "update", photo_id, row.session_id, row.original_filename)
    await db.commit()
    return {
        "message": f"Photo {action}d successfully.",
        "action": action,
        "photo_id": photo_id,
        "new_likes_count": row.likes,
    }


@router.post("/toggle-pin/{photo_id}")
async def toggle_pin(
    photo_id: str, request: Request, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)
):
    action = (await _json_body(request)).get("action")
    if action not in ("pin", "unpin"):
        return _error("Action must be 'pin' or 'unpin'.", 400)

    photo = await db.get(Photo, photo_id)
    if not photo:
        return _error("Photo not found.", 404)
    # Locked, so two pins at once can't go over the limit
    session = await db.get(PhotoSession, photo.session_id, with_for_update=True)
    if not caller.can(Access.OWNER, session):
        return _forbidden()

    pinned = (await db.scalars(_pinned_photos(session.id))).all()
    is_pinned = photo_id in [other.id for other in pinned]
    if action == "pin" and not is_pinned:
        if len(pinned) >= MAX_PINNED:
            return _error(f"Only {MAX_PINNED} photos can be pinned.", 409)
        photo.pinned_at = utcnow()
    elif action == "unpin":
        photo.pinned_at = None

    # The website loads an album's cover again when this changes
    session.updated_at = utcnow()
    await services.notify_photo(db, "update", photo.id, session.id, photo.original_filename)
    await services.notify_session(db, "update", session.id, session.device_id)
    await db.commit()
    return {"photo_id": photo_id, "pinned": action == "pin"}


@router.post("/get-or-create-short-code")
async def get_or_create_short_code(
    request: Request, caller: Caller = Depends(get_caller), db: AsyncSession = Depends(get_db)
):
    data = await _json_body(request)
    session_id = data.get("session_id")
    role = str(data.get("role_id") or "").lower()
    full_url = data.get("full_url")

    if not session_id or not role or not full_url:
        return _error("session_id, role_id, and full_url are required", 400)
    if role not in ROLES:
        return _error("role_id must be viewer, editor, or owner", 400)

    session = await db.get(PhotoSession, str(session_id))
    if not session:
        return _error("Session not found.", 404)
    if not caller.can(Access[role.upper()], session):
        return _forbidden()

    code_column = getattr(PhotoSession, f"short_code_{role}")
    # Only fills an empty code, so two requests at once end up with the same one
    await db.execute(
        update(PhotoSession)
        .where(PhotoSession.id == str(session_id), code_column.is_(None))
        .values({f"short_code_{role}": secrets.token_urlsafe(5), f"full_url_{role}": str(full_url)})
    )
    await db.commit()

    code = await db.scalar(select(code_column).where(PhotoSession.id == str(session_id)))
    if not code:
        return _error("Session not found.", 404)
    return {"shortCode": code}


@router.get("/resolve-short-code/{code}")
async def resolve_short_code(code: str, db: AsyncSession = Depends(get_db)):
    session = await db.scalar(
        select(PhotoSession).where(or_(*(getattr(PhotoSession, f"short_code_{role}") == code for role in ROLES)))
    )
    if not session:
        return _error("Short code not found.", 404)

    for role in ROLES:
        if getattr(session, f"short_code_{role}") == code:
            full_url = getattr(session, f"full_url_{role}")
            if full_url:
                return {"fullUrl": full_url}
    return _error("Short code resolved but full URL not found.", 404)


def _live_stream(topic: str) -> StreamingResponse:
    return StreamingResponse(
        realtime.sse_generator(services.CHANNEL, topic),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/photosession/{session_id}/live")
async def photo_session_live(session_id: str):
    return _live_stream(services.session_topic(session_id))


@router.get("/device/{device_id}/live")
async def device_live(device_id: str):
    return _live_stream(services.device_topic(device_id))
