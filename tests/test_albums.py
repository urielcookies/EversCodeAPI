"""
Storage limits.

Needs an empty PostgreSQL database whose name has "test" in it, after `alembic upgrade head`:
    DATABASE_URL=postgresql+asyncpg://.../everspass_test python -m unittest tests.test_albums

Logins and the photo storage are stand-ins, so nothing is uploaded.
"""

import unittest
from unittest.mock import patch

import httpx
from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from apps.everspass import auth, services
from apps.everspass.models import PhotoSession
from core import storage
from core.config import settings
from core.database import get_db
from main import app

if "test" not in (make_url(settings.DATABASE_URL).database or ""):
    raise RuntimeError("These tests empty the EversPass tables, so the database's name must have 'test' in it")

GB = 1024 ** 3
PHOTO = b"\xff\xd8\xff" + b"0" * 97
ALICE = {"Authorization": "Bearer user_alice"}
GUEST = {"X-Guest-Key": "g" * 40}

engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
Session = async_sessionmaker(engine, expire_on_commit=False)


async def use_test_db():
    async with Session() as db:
        yield db


class AlbumTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def account(token: str) -> str:
            return token

        async def store(source, filename, content_type, session_id):
            return {"file_key": f"{session_id}/{filename}"}, (10, 10)

        async def delete_files(bucket, keys):
            return None

        for target, name, value in (
            (auth, "_get_account_id", account),
            (services, "store_media", store),
            (storage, "delete_files", delete_files),
            (settings, "EVERSPASS_FREE_TIER_QUOTA_BYTES", 3 * GB),
            (settings, "EVERSPASS_ACCOUNT_QUOTA_BYTES", 5 * GB),
        ):
            change = patch.object(target, name, value)
            change.start()
            self.addCleanup(change.stop)

        app.dependency_overrides[get_db] = use_test_db
        self.addCleanup(app.dependency_overrides.clear)
        async with Session() as db:
            await db.execute(text("TRUNCATE everspass_sessions, everspass_photos"))
            await db.commit()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://api.test/everspass")
        self.addAsyncCleanup(self.client.aclose)

    async def make_album(self, headers: dict[str, str]) -> dict:
        return (await self.client.post("/create-session", json={"name": "Party"}, headers=headers)).json()

    async def fill(self, album: dict, size: int) -> None:
        async with Session() as db:
            await db.execute(update(PhotoSession).where(PhotoSession.id == album["id"]).values(total_photos_bytes=size))
            await db.commit()

    async def upload(self, album: dict, name: str, headers: dict[str, str]) -> dict:
        files = [("image", (name, PHOTO, "image/jpeg"))]
        return (await self.client.post(f"/upload-photos/{album['id']}", files=files, headers=headers)).json()

    async def add_photos(self, album: dict, count: int, headers: dict[str, str] = ALICE) -> list[str]:
        uploads = [await self.upload(album, f"{number}.jpg", headers) for number in range(count)]
        return [result["successful_uploads"][0]["record_id"] for result in uploads]

    async def get_page(self, album: dict, **params: int) -> dict:
        return (await self.client.get(f"/photosession/{album['id']}/photos", params=params)).json()

    async def test_accounts_get_more_storage_than_guests(self):
        for headers, limit in ((GUEST, 3 * GB), (ALICE, 5 * GB)):
            with self.subTest(limit=limit):
                album = await self.make_album(headers)
                self.assertEqual((await self.get_page(album))["storageLimit"], limit)

                await self.fill(album, limit - len(PHOTO))
                self.assertEqual((await self.upload(album, "fits.jpg", headers))["successful_uploads_count"], 1)
                refused = (await self.upload(album, "too-much.jpg", headers))["failed_uploads"][0]
                self.assertEqual((refused["error"], refused["quota_bytes"]), ("Storage quota exceeded", limit))

    async def test_a_guest_who_adds_to_an_accounts_album_uses_the_accounts_storage(self):
        album = await self.make_album(ALICE)
        await self.fill(album, 4 * GB)
        added = await self.upload(album, "guest.jpg", {**GUEST, "X-Album-Key": album["editor_key"]})
        self.assertEqual(added["successful_uploads_count"], 1)

    async def test_someone_over_the_limit_keeps_their_photos_and_only_cannot_add_more(self):
        album = await self.make_album(GUEST)
        await self.add_photos(album, 2, GUEST)
        await self.fill(album, 4 * GB)
        self.assertEqual((await self.upload(album, "more.jpg", GUEST))["failed_uploads_count"], 1)
        self.assertEqual((await self.get_page(album))["totalItems"], 2)

    async def test_logging_in_brings_the_larger_limit(self):
        album = await self.make_album(GUEST)
        await self.fill(album, 4 * GB)
        await self.client.post("/move-sessions", json={}, headers={**ALICE, **GUEST})
        self.assertEqual((await self.get_page(album))["storageLimit"], 5 * GB)
        self.assertEqual((await self.upload(album, "more.jpg", ALICE))["successful_uploads_count"], 1)
