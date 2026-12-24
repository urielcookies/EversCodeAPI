"""
Copy the EversPass sessions that have not expired from PocketBase, with their photos.
PocketBase is only read.

Usage:
    python scripts/copy_everspass_sessions.py          # practice: shows what would be copied
    python scripts/copy_everspass_sessions.py --save   # copy

Needs DATABASE_URL, the R2 keys and the EVERSPASS_R2 settings. Safe to run again.
IDs and short links stay the same.
"""

import argparse
import asyncio
import io
import os
import sys
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from apps.everspass import services  # noqa: E402
from apps.everspass.models import Photo, PhotoSession  # noqa: E402
from core.database import AsyncSessionLocal  # noqa: E402

POCKETBASE_URL = os.getenv("POCKETBASE_URL", "https://everscode-db.up.railway.app")
ROLES = ("viewer", "editor", "owner")


def parse_date(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def fetch_all(client: httpx.AsyncClient, collection: str, record_filter: str) -> list[dict]:
    records: list[dict] = []
    page = 1
    while True:
        response = await client.get(
            f"/api/collections/{collection}/records",
            params={"filter": record_filter, "page": page, "perPage": 500},
        )
        response.raise_for_status()
        data = response.json()
        records.extend(data["items"])
        if page >= data["totalPages"]:
            return records
        page += 1


def session_from(record: dict) -> PhotoSession:
    links = {}
    for role in ROLES:
        links[f"short_code_{role}"] = record.get(f"short_code_{role}") or None
        links[f"full_url_{role}"] = record.get(f"full_url_{role}") or None
    return PhotoSession(
        id=record["id"],
        device_id=record["device_id"],
        name=record["name"],
        expires_at=parse_date(record["expires_at"]),
        total_photos=int(record.get("total_photos") or 0),
        total_photos_bytes=int(record.get("total_photos_bytes") or 0),
        quota_bytes_used=int(record.get("quota_bytes_used") or 0),
        created_at=parse_date(record["created"]),
        updated_at=parse_date(record["updated"]),
        **links,
    )


async def copy(client: httpx.AsyncClient, save: bool) -> int:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    sessions = await fetch_all(client, "everspass_sessions", f'expires_at > "{now}"')
    print(f"{len(sessions)} active sessions")
    failures = 0

    for record in sessions:
        photos = await fetch_all(client, "everspass_photos", f'session_id = "{record["id"]}"')
        print(f"  session {record['id']}: {len(photos)} files")
        if not save:
            continue

        async with AsyncSessionLocal() as db:
            # merge inserts or updates, so a second run picks up newer counts and links
            await db.merge(session_from(record))
            await db.commit()

            for photo in photos:
                existing = await db.get(Photo, photo["id"])
                if existing:
                    existing.likes = int(photo.get("likes") or 0)
                    await db.commit()
                    continue
                try:
                    response = await client.get(f"/api/files/everspass_photos/{photo['id']}/{photo['image_url']}")
                    response.raise_for_status()
                    content_type = services.sniff_type(response.content[:32])
                    if not content_type:
                        raise ValueError("unsupported file type")
                    keys = await services.store_media(
                        io.BytesIO(response.content), photo["originalFilename"], content_type, record["id"]
                    )
                    db.add(Photo(
                        id=photo["id"],
                        session_id=record["id"],
                        original_filename=photo["originalFilename"],
                        size=int(photo.get("size") or len(response.content)),
                        media_type="video" if content_type.startswith("video/") else "photo",
                        likes=int(photo.get("likes") or 0),
                        created_at=parse_date(photo["created"]),
                        **keys,
                    ))
                    await db.commit()
                except Exception as error:
                    await db.rollback()
                    failures += 1
                    print(f"    could not copy file {photo['id']}: {type(error).__name__}")

    print("Done" if save else "Practice run: nothing was copied")
    if failures:
        print(f"{failures} files failed. Run it again")
    return failures


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--save", action="store_true", help="copy instead of only listing")
    args = parser.parse_args()
    async with httpx.AsyncClient(base_url=POCKETBASE_URL, timeout=120) as client:
        failures = await copy(client, args.save)
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
