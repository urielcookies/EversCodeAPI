"""
Storage limits, pinned photos, and albums that are about to be deleted.

Needs an empty PostgreSQL database whose name has "test" in it, after `alembic upgrade head`:
    DATABASE_URL=postgresql+asyncpg://.../everspass_test python -m unittest tests.test_albums

Logins, the photo storage and the email service are stand-ins, so nothing is uploaded or sent.
"""

import asyncio
import json
import unittest
from datetime import timedelta
from functools import partial
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from apps.everspass import auth, cleanup, reminders, services
from apps.everspass.models import PhotoSession, utcnow
from core import storage
from core.config import settings
from core.database import get_db
from main import app

if "test" not in (make_url(settings.DATABASE_URL).database or ""):
    raise RuntimeError("These tests empty the EversPass tables, so the database's name must have 'test' in it")

GB = 1024 ** 3
PHOTO = b"\xff\xd8\xff" + b"0" * 97
ALICE = {"Authorization": "Bearer user_alice"}
BOB = {"Authorization": "Bearer user_bob"}
GUEST = {"X-Guest-Key": "g" * 40}

engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
Session = async_sessionmaker(engine, expire_on_commit=False)


async def use_test_db():
    async with Session() as db:
        yield db


class AlbumTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.names: dict[str, str] = {}

        async def account(token: str) -> tuple[str, str | None]:
            # Logins from before the address was added to them have none
            return token, None if token == "user_old" else f"{self.names.get(token, token)}@example.test"

        async def store(source, filename, content_type, session_id):
            return {"file_key": f"{session_id}/{filename}"}, (10, 10)

        async def delete_files(bucket, keys):
            return None

        for target, name, value in (
            (auth, "_get_account", account),
            (services, "store_media", store),
            (storage, "delete_files", delete_files),
            (cleanup, "AsyncSessionLocal", Session),
            (reminders, "AsyncSessionLocal", Session),
            (settings, "RESEND_API_KEY", "made-up"),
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

        # From here on, everything that the server asks other services comes here
        self.emails: list[dict] = []
        self.email_status = 200
        change = patch.object(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(self.answer)))
        change.start()
        self.addCleanup(change.stop)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.url.host, "api.resend.com")
        if self.email_status == 200:
            self.emails.append({**json.loads(request.content), "key": request.headers["Idempotency-Key"]})
        return httpx.Response(self.email_status, json={})

    async def end_in(self, album: dict, minutes: float) -> None:
        async with Session() as db:
            ends = utcnow() + timedelta(minutes=minutes)
            await db.execute(update(PhotoSession).where(PhotoSession.id == album["id"]).values(expires_at=ends))
            await db.commit()

    async def get_album(self, album: dict) -> PhotoSession | None:
        async with Session() as db:
            return await db.get(PhotoSession, album["id"])

    async def keep(self, album: dict, headers: dict[str, str] = ALICE) -> httpx.Response:
        return await self.client.post(f"/photosession/{album['id']}/keep", headers=headers)

    async def make_album(self, headers: dict[str, str], **details: str) -> dict:
        return (await self.client.post("/create-session", json={"name": "Party", **details}, headers=headers)).json()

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

    async def pin(self, photo_id: str, action: str = "pin", headers: dict[str, str] = ALICE) -> httpx.Response:
        return await self.client.post(f"/toggle-pin/{photo_id}", json={"action": action}, headers=headers)

    async def get_page(self, album: dict, **params: int) -> dict:
        return (await self.client.get(f"/photosession/{album['id']}/photos", params=params)).json()

    async def get_pinned(self, album: dict) -> list[str]:
        return [photo["id"] for photo in (await self.get_page(album))["pinned"]]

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

    async def test_photos_are_pinned_in_order_up_to_three(self):
        album = await self.make_album(ALICE)
        first, second, third, fourth = await self.add_photos(album, 4)
        self.assertEqual(await self.get_pinned(album), [])
        for photo_id in (third, first, second):
            self.assertEqual((await self.pin(photo_id)).json(), {"photo_id": photo_id, "pinned": True})
        self.assertEqual((await self.pin(fourth)).status_code, 409)
        self.assertEqual((await self.pin(third)).status_code, 200)
        self.assertEqual(await self.get_pinned(album), [third, first, second])

        self.assertEqual((await self.pin(third, "unpin")).json(), {"photo_id": third, "pinned": False})
        self.assertEqual((await self.pin(fourth)).status_code, 200)
        self.assertEqual(await self.get_pinned(album), [first, second, fourth])

    async def test_pins_at_the_same_time_stay_within_the_limit(self):
        album = await self.make_album(ALICE)
        photo_ids = await self.add_photos(album, 6)
        answers = await asyncio.gather(*(self.pin(photo_id) for photo_id in photo_ids))
        self.assertEqual(sorted(answer.status_code for answer in answers), [200] * 3 + [409] * 3)
        self.assertEqual(len(await self.get_pinned(album)), 3)

    async def test_pinned_photos_come_with_every_page_and_the_order_of_the_rest_stays(self):
        album = await self.make_album(ALICE)
        photo_ids = await self.add_photos(album, 3)
        await self.pin(photo_ids[0])
        page = await self.get_page(album, perPage=1)
        self.assertEqual([photo["id"] for photo in page["items"]], [photo_ids[2]])
        self.assertEqual([photo["id"] for photo in page["pinned"]], [photo_ids[0]])

    async def test_only_the_owner_can_pin(self):
        album = await self.make_album(ALICE)
        photo_id, = await self.add_photos(album, 1)
        for headers in ({}, GUEST, {"Authorization": "Bearer user_bob"}, {"X-Album-Key": album["editor_key"]}):
            with self.subTest(headers=headers):
                self.assertEqual((await self.pin(photo_id, headers=headers)).status_code, 403)
        self.assertEqual((await self.pin(photo_id, headers={"X-Album-Key": album["owner_key"]})).status_code, 200)

    async def test_wrong_requests_are_refused(self):
        album = await self.make_album(ALICE)
        photo_id, = await self.add_photos(album, 1)
        self.assertEqual((await self.pin(photo_id, "stick")).status_code, 400)
        self.assertEqual((await self.pin("missing")).status_code, 404)

    async def test_pinning_updates_the_album_and_deleting_a_photo_unpins_it(self):
        album = await self.make_album(ALICE)
        photo_id, = await self.add_photos(album, 1)
        before = (await self.client.get(f"/find-session/{album['id']}")).json()["record"]["updated"]
        await self.pin(photo_id)
        after = (await self.client.get(f"/find-session/{album['id']}")).json()["record"]["updated"]
        self.assertGreater(after, before)
        await self.client.delete(f"/delete-photo/{photo_id}", headers=ALICE)
        self.assertEqual(await self.get_pinned(album), [])

    async def test_an_account_gets_one_email_in_the_last_half_hour(self):
        album = await self.make_album(ALICE)
        await self.end_in(album, 31)
        await reminders.remind_owners()
        self.assertEqual(self.emails, [])

        await self.end_in(album, 29)
        before = (await self.get_album(album)).updated_at
        # Two servers at the same time, like during a restart, and then the next run
        await asyncio.gather(reminders.remind_owners(), reminders.remind_owners())
        await reminders.remind_owners()
        self.assertEqual([email["to"] for email in self.emails], [["user_alice@example.test"]])
        self.assertIn(f"/albums/photos/{album['id']}", self.emails[0]["html"])
        self.assertEqual((await self.get_album(album)).updated_at, before)

    async def test_guests_and_albums_that_ended_get_no_email(self):
        await self.end_in(await self.make_album(GUEST), 10)
        await self.end_in(await self.make_album(ALICE), -1)
        await self.end_in(await self.make_album({"Authorization": "Bearer user_old"}), 10)
        await reminders.remind_owners()
        self.assertEqual(self.emails, [])

    async def test_an_older_album_gets_its_address_when_its_owner_comes_back(self):
        album = await self.make_album({"Authorization": "Bearer user_old"})
        await self.end_in(album, 20)
        await reminders.remind_owners()
        self.assertEqual(self.emails, [])

        before = (await self.get_album(album)).updated_at
        with patch.object(auth, "_get_account", AsyncMock(return_value=("user_old", "new@example.test"))):
            listed = (await self.client.get("/load-session", headers={"Authorization": "Bearer user_old"})).json()
        self.assertNotIn("new@example.test", json.dumps(listed))
        self.assertEqual((await self.get_album(album)).updated_at, before)
        await reminders.remind_owners()
        self.assertEqual([email["to"] for email in self.emails], [["new@example.test"]])

    async def test_a_changed_address_is_used_and_nobody_else_gets_it(self):
        album = await self.make_album(ALICE)
        others = await self.make_album(BOB)
        self.names["user_alice"] = "alice.new"
        await self.client.get("/load-session", headers=ALICE)
        self.assertEqual((await self.get_album(album)).owner_email, "alice.new@example.test")
        self.assertEqual((await self.get_album(others)).owner_email, "user_bob@example.test")
        for headers in (ALICE, BOB, GUEST, {}):
            self.assertNotIn("@example.test", (await self.client.get(f"/find-session/{album['id']}", headers=headers)).text)

    async def test_a_guests_album_gets_the_address_when_it_moves_to_an_account(self):
        album = await self.make_album(GUEST)
        self.assertIsNone((await self.get_album(album)).owner_email)
        await self.client.post("/move-sessions", headers={**ALICE, **GUEST}, json={})
        self.assertEqual((await self.get_album(album)).owner_email, "user_alice@example.test")

    async def test_no_email_goes_out_without_the_key(self):
        album = await self.make_album(ALICE)
        await self.end_in(album, 10)
        with patch.object(settings, "RESEND_API_KEY", ""):
            await reminders.remind_owners()
        self.assertEqual(self.emails, [])
        self.assertIsNone((await self.get_album(album)).reminded_for)

    async def test_a_failed_email_is_tried_again(self):
        await self.end_in(await self.make_album(ALICE), 20)
        self.email_status = 500
        with self.assertLogs("everspass.reminders", "ERROR"):
            await reminders.remind_owners()
        self.email_status = 200
        await reminders.remind_owners()
        self.assertEqual(len(self.emails), 1)

    async def test_the_email_is_in_the_albums_language_and_escapes_its_name(self):
        await self.end_in(await self.make_album(ALICE, name="Ana & <b>Luis</b>\nBoda", language="es"), 20)
        await self.end_in(await self.make_album(BOB, language="xx"), 20)
        await reminders.remind_owners()
        emails = {email["to"][0]: email for email in self.emails}
        spanish = emails["user_alice@example.test"]
        self.assertEqual(spanish["subject"], "Ana & <b>Luis</b> Boda está por borrarse")
        self.assertIn("Ana &amp; &lt;b&gt;Luis&lt;/b&gt;", spanish["html"])
        self.assertEqual(emails["user_bob@example.test"]["subject"], "Party is about to be deleted")

    async def test_keeping_an_album_gives_24_hours_from_now_and_a_new_email_later(self):
        album = await self.make_album(ALICE)
        await self.end_in(album, 20)
        await reminders.remind_owners()

        response = await self.keep(album)
        self.assertEqual(response.status_code, 200)
        left = (await self.get_album(album)).expires_at - utcnow()
        self.assertTrue(timedelta(hours=23, minutes=59) < left <= timedelta(hours=24))
        await cleanup.remove_expired_sessions()
        self.assertIsNotNone(await self.get_album(album))

        await self.end_in(album, 25)
        await reminders.remind_owners()
        self.assertEqual(len({email["key"] for email in self.emails}), 2)

    async def test_keeping_never_makes_an_album_shorter(self):
        album = await self.make_album(ALICE)
        await self.end_in(album, 72 * 60)
        await self.keep(album)
        self.assertGreater((await self.get_album(album)).expires_at, utcnow() + timedelta(hours=71))

    async def test_only_the_account_it_belongs_to_can_keep_an_album(self):
        album = await self.make_album(ALICE)
        for headers in (BOB, GUEST, {}, {**GUEST, "X-Album-Key": album["editor_key"]}, {**GUEST, "X-Album-Key": album["owner_key"]}):
            with self.subTest(headers=headers):
                self.assertEqual((await self.keep(album, headers)).status_code, 403)
        guests = await self.make_album(GUEST)
        self.assertEqual((await self.keep(guests, GUEST)).status_code, 403)
        self.assertEqual((await self.keep({"id": "nothing"})).status_code, 404)

    async def test_an_album_that_ended_cannot_be_kept(self):
        album = await self.make_album(ALICE)
        await self.end_in(album, -1)
        self.assertEqual((await self.keep(album)).status_code, 404)
        await cleanup.remove_expired_sessions()
        self.assertIsNone(await self.get_album(album))

    async def test_the_cleanup_leaves_an_album_that_was_kept_while_it_was_running(self):
        first, second = await self.make_album(ALICE), await self.make_album(ALICE)
        await self.end_in(first, -2)
        await self.end_in(second, -1)
        removed = []

        async def remove(db, session_id, device_id):
            removed.append(session_id)
            # The other album gets more time after the cleanup already listed both
            await self.end_in(second if session_id == first["id"] else first, 60)
            await db.commit()

        with patch.object(cleanup, "remove_session", remove):
            await cleanup.remove_expired_sessions()
        self.assertEqual(len(removed), 1)

    async def test_an_album_that_is_losing_its_files_cannot_be_kept(self):
        album = await self.make_album(ALICE)
        await self.add_photos(album, 1)
        await self.end_in(album, 0.02)
        await asyncio.sleep(1.3)
        answers = []

        async def delete_files(bucket, keys):
            answers.append(asyncio.create_task(self.keep(album)))
            await asyncio.sleep(0.3)
            self.assertFalse(answers[0].done() and answers[0].result().status_code == 200)

        with patch.object(storage, "delete_files", delete_files):
            await cleanup.remove_expired_sessions()
        self.assertEqual((await answers[0]).status_code, 404)
        self.assertIsNone(await self.get_album(album))
