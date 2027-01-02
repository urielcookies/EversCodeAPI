"""
Saved AI keys, and asking the AI company with them.

Needs an empty PostgreSQL database whose name has "test" in it, after `alembic upgrade head`:
    DATABASE_URL=postgresql+asyncpg://.../everspass_test python -m unittest tests.test_ai

Logins and the AI company are stand-ins, and the keys are made up, so nothing is sent or paid.
"""

import asyncio
import base64
import contextlib
import json
import logging
import time
import unittest
from unittest.mock import patch

import httpx
import uvicorn
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from apps.everspass import ai, ai_keys, auth
from core.config import settings
from main import app

if "test" not in (make_url(settings.DATABASE_URL).database or ""):
    raise RuntimeError("These tests empty the table with the AI keys, so the database's name must have 'test' in it")

KEY = "sk-made-up-for-the-tests-1234"
OTHER_KEY = "sk-another-made-up-key-5678"
SECRET = base64.b64encode(b"a" * 32).decode()
OTHER_SECRET = base64.b64encode(b"b" * 32).decode()
ALICE = {"Authorization": "Bearer user_alice"}
BOB = {"Authorization": "Bearer user_bob"}
GUEST = {"X-Guest-Key": "g" * 40}
PICTURE = "data:image/jpeg;base64,c2VjcmV0IHBob3Rv"
QUESTION = {
    "messages": [
        {"role": "system", "content": "You edit photos"},
        {"role": "user", "content": [{"type": "text", "text": "private words"}, {"type": "image_url", "image_url": {"url": PICTURE}}]},
        {
            "role": "assistant", "content": None, "reasoning_content": "Hm",
            "tool_calls": [{"id": "1", "type": "function", "function": {"name": "set_light", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "1", "content": [{"type": "text", "text": "done"}]},
    ],
    "tools": [{"type": "function", "function": {"name": "set_light", "description": "Light", "parameters": {"type": "object"}}}],
}
ANSWER = {"role": "assistant", "content": "It is brighter now.", "reasoning_content": "Thinking", "tool_calls": None}

engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
Session = async_sessionmaker(engine, expire_on_commit=False)


class Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.setFormatter(logging.Formatter("%(name)s %(message)s"))
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class PretendCompany:
    """A real little server, so it also notices when someone hangs up."""

    def __init__(self):
        self.asked: list[dict] = []
        self.keys: list[str] = []
        self.statuses: list[int] = []
        self.body: str | None = None
        self.is_stuck = False
        self.left = asyncio.Event()

    async def __call__(self, scope, receive, send):
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        self.asked.append(json.loads(body))
        self.keys.append(dict(scope["headers"])[b"authorization"].decode())
        if self.is_stuck:
            while (await receive())["type"] != "http.disconnect":
                pass
            self.left.set()
            return
        status = self.statuses.pop(0) if self.statuses else 200
        good = {"choices": [{"message": ANSWER, "finish_reason": "stop"}]}
        bad = {"error": {"message": f"Not with {self.keys[-1]} and {PICTURE}"}}
        answer = self.body if self.body is not None else json.dumps(good if status == 200 else bad)
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": answer.encode()})


@contextlib.asynccontextmanager
async def serve(application):
    server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=0, lifespan="off", log_level="info", log_config=None))
    running = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await running


class AiTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def account(token: str) -> tuple[str, None]:
            if token == "ran-out":
                raise auth.HTTPException(401, "Unauthorized")
            return token, None

        self.logs = Logs()
        root = logging.getLogger()
        level = root.level
        root.addHandler(self.logs)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, level)
        self.addCleanup(root.removeHandler, self.logs)

        self.company = PretendCompany()
        address = await self.enterAsyncContext(serve(self.company))
        api = await self.enterAsyncContext(serve(app))
        deepseek = ai.COMPANIES["deepseek"]
        for target, name, value in (
            (auth, "_get_account", account),
            (ai, "AsyncSessionLocal", Session),
            (ai, "COMPANIES", {"deepseek": ai.Company(f"{address}/chat", deepseek.models, deepseek.settings)}),
            (ai, "RETRY_AFTER_SECONDS", 0),
            (ai, "_running", {}),
            (ai, "_started", {}),
            (settings, "R2_SECRET_ACCESS_KEY", SECRET),
        ):
            change = patch.object(target, name, value)
            change.start()
            self.addCleanup(change.stop)
        async with Session() as db:
            await db.execute(text("TRUNCATE everspass_ai_keys"))
            await db.commit()
        self.client = await self.enterAsyncContext(httpx.AsyncClient(base_url=f"{api}/everspass", timeout=20))
        self.answers: list[str] = []

    async def call(self, method: str, path: str, headers: dict[str, str] = ALICE, **details) -> httpx.Response:
        answer = await self.client.request(method, path, headers=headers, **details)
        self.answers.append(f"{answer.headers} {answer.text}")
        return answer

    async def save(self, key: str = KEY, headers: dict[str, str] = ALICE) -> httpx.Response:
        return await self.call("PUT", "/ai-key", headers, json={"key": key})

    async def show(self, headers: dict[str, str] = ALICE) -> dict | None:
        return (await self.call("GET", "/ai-key", headers)).json()["key"]

    async def ask(self, headers: dict[str, str] = ALICE, **changes) -> httpx.Response:
        return await self.call("POST", "/ai-chat", headers, json={**QUESTION, **changes})

    async def rows(self) -> list:
        async with Session() as db:
            return (await db.execute(text("SELECT * FROM everspass_ai_keys ORDER BY account_id"))).mappings().all()

    async def assert_problem(self, answer: httpx.Response, status: int, code: str) -> None:
        self.assertEqual((answer.status_code, answer.json()), (status, {"error": code}))

    async def test_a_new_key_replaces_the_old_one(self):
        self.assertIsNone(await self.show())
        self.assertEqual((await self.save(f" {KEY}\n")).json()["key"], {"end": "1234", "company": "deepseek", "model": "deepseek-flash"})
        first = (await self.rows())[0]
        await self.save(OTHER_KEY)
        self.assertEqual((await self.show())["end"], "5678")
        rows = await self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["created_at"], first["created_at"])
        self.assertGreater(rows[0]["updated_at"], first["updated_at"])
        await self.ask()
        self.assertEqual(self.company.keys, [f"Bearer {OTHER_KEY}"])

        self.assertIsNone((await self.call("DELETE", "/ai-key")).json()["key"])
        self.assertEqual(await self.rows(), [])
        await self.assert_problem(await self.ask(), 404, "no-key")
        self.assertEqual((await self.call("DELETE", "/ai-key")).status_code, 200)

    async def test_everyone_has_only_their_own_key(self):
        await self.save()
        self.assertIsNone(await self.show(BOB))
        await self.assert_problem(await self.ask(BOB), 404, "no-key")
        await self.call("DELETE", "/ai-key", BOB)
        self.assertEqual((await self.show())["end"], "1234")
        # A row that someone copies to another account is worth nothing there
        async with Session() as db:
            await db.execute(text(
                "INSERT INTO everspass_ai_keys SELECT 'user_bob', encrypted_key, key_end, company, model, created_at, updated_at FROM everspass_ai_keys"
            ))
            await db.commit()
        self.assertIsNone(await self.show(BOB))
        await self.assert_problem(await self.ask(BOB), 404, "no-key")
        self.assertEqual(self.company.asked, [])

    async def test_nothing_works_without_a_login(self):
        for headers in ({}, GUEST, {"Authorization": "Bearer ran-out"}, {"Authorization": "Basic x"}):
            for method, path in (("GET", "/ai-key"), ("PUT", "/ai-key"), ("DELETE", "/ai-key"), ("POST", "/ai-chat")):
                with self.subTest(headers=headers, method=method):
                    self.assertEqual((await self.call(method, path, headers, json=QUESTION)).status_code, 401)

    async def test_without_a_good_secret_only_ai_is_off(self):
        await self.save()
        for secret in ("", "short", "a" * 31):
            with self.subTest(secret=secret), patch.object(settings, "R2_SECRET_ACCESS_KEY", secret):
                await self.assert_problem(await self.call("GET", "/ai-key"), 503, "not-available")
                await self.assert_problem(await self.save(OTHER_KEY), 503, "not-available")
                await self.assert_problem(await self.ask(), 503, "not-available")
                self.assertEqual((await self.client.get("/check-deviceid-exists/nobody")).status_code // 100, 2)
        self.assertEqual((await self.show())["end"], "1234")

    async def test_another_secret_cannot_read_the_key_and_pasting_it_again_repairs_that(self):
        await self.save()
        with patch.object(settings, "R2_SECRET_ACCESS_KEY", OTHER_SECRET):
            self.assertIsNone(await self.show())
            await self.assert_problem(await self.ask(), 404, "no-key")
            await self.save()
            self.assertEqual((await self.ask()).status_code, 200)

    async def test_something_that_is_no_key_is_refused_and_the_old_one_stays(self):
        await self.save()
        for body in (b"", b"{", b"[]", b'{"key": 5}', b'{"key": "hello"}', json.dumps({"key": "sk-" + "a" * 5000}).encode(),
                     json.dumps({"key": f"{KEY}\nx: y"}).encode(), json.dumps({"key": "sk-ümlaut-made-up-for-tests"}).encode()):
            with self.subTest(body=body[:30]):
                await self.assert_problem(await self.call("PUT", "/ai-key", content=body), 400, "bad-key")
        self.assertEqual((await self.show())["end"], "1234")

    async def test_only_what_the_chat_needs_gets_through(self):
        await self.save()
        answer = await self.ask(
            model="expensive", max_tokens=999999, stream=True, user="x", address="http://elsewhere.test", tool_choice="none",
            messages=[*QUESTION["messages"], {"role": "user", "content": "Hi", "name": "x", "extra": 1}],
        )
        self.assertEqual(answer.json(), {
            "message": {"role": "assistant", "content": "It is brighter now.", "reasoning_content": "Thinking"}, "is_cut_off": False,
        })
        self.assertEqual(self.company.asked, [{
            "model": "deepseek-flash", "thinking": {"type": "enabled"}, "reasoning_effort": "high", "max_tokens": 12000,
            "messages": [*QUESTION["messages"], {"role": "user", "content": "Hi"}], "tools": QUESTION["tools"], "tool_choice": "none",
        }])

    async def test_a_question_in_another_shape_is_refused(self):
        await self.save()
        outside = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://elsewhere.test/a.jpg"}}]}]
        for changes in ({"messages": []}, {"messages": "x"}, {"messages": [{"role": "boss", "content": "x"}]}, {"messages": outside},
                        {"tools": [{"type": "web_search"}]}, {"tool_choice": "required"}):
            with self.subTest(changes=changes):
                await self.assert_problem(await self.ask(**changes), 400, "bad-question")
        self.assertEqual(self.company.asked, [])

    async def test_each_problem_of_the_company_has_its_own_code(self):
        await self.save()
        for statuses, status, code, asked in (
            ([401], 502, "wrong-key", 1), ([403], 502, "wrong-key", 1), ([402], 402, "no-money", 1), ([429], 429, "too-many", 1),
            ([400], 502, "failed", 1), ([302], 502, "failed", 1), ([500, 503], 502, "company-down", 2),
        ):
            with self.subTest(statuses=statuses):
                self.company.asked.clear()
                self.company.statuses = list(statuses)
                await self.assert_problem(await self.ask(), status, code)
                self.assertEqual(len(self.company.asked), asked)
        self.company.statuses = [500]
        self.assertEqual((await self.ask()).status_code, 200)
        for body in ("<html>", "{}", "[]", '{"choices": []}', '{"choices": [{"message": null}]}'):
            with self.subTest(body=body):
                self.company.body = body
                await self.assert_problem(await self.ask(), 502, "failed")
        nowhere = ai.Company("http://127.0.0.1:1/chat", ("deepseek-flash",), {})
        with patch.object(ai, "COMPANIES", {"deepseek": nowhere}):
            await self.assert_problem(await self.ask(), 502, "company-down")

    async def test_an_answer_that_takes_too_long_ends(self):
        await self.save()
        self.company.is_stuck = True
        with patch.object(ai, "MAX_ANSWER_SECONDS", 0.3):
            await self.assert_problem(await self.ask(), 504, "too-slow")
        await asyncio.wait_for(self.company.left.wait(), 3)
        self.assertEqual(ai._running, {})

    async def test_cancel_stops_the_request_to_the_company_too(self):
        await self.save()
        self.company.is_stuck = True
        asking = asyncio.create_task(self.ask())
        while not self.company.asked:
            await asyncio.sleep(0.01)
        asking.cancel()
        await asyncio.wait_for(self.company.left.wait(), 3)
        for _ in range(100):
            if not ai._running:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(ai._running, {})
        self.company.is_stuck = False
        self.assertEqual((await self.ask()).status_code, 200)

    async def test_limits_count_for_each_account(self):
        await self.save()
        await self.save(OTHER_KEY, BOB)
        self.company.is_stuck = True
        waiting = [asyncio.create_task(self.ask()) for _ in range(ai.MAX_AT_ONCE)]
        while len(self.company.asked) < ai.MAX_AT_ONCE:
            await asyncio.sleep(0.01)
        await self.assert_problem(await self.ask(), 429, "too-many")
        self.company.is_stuck = False
        self.assertEqual((await self.ask(BOB)).status_code, 200)
        with patch.object(ai, "MAX_AT_ONCE_TOGETHER", ai.MAX_AT_ONCE):
            await self.assert_problem(await self.ask(BOB), 429, "too-many")
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        while ai._running:
            await asyncio.sleep(0.01)

        ai._started.clear()
        for _ in range(ai.MAX_PER_MINUTE):
            self.assertEqual((await self.ask()).status_code, 200)
        await self.assert_problem(await self.ask(), 429, "too-many")
        self.assertEqual((await self.ask(BOB)).status_code, 200)
        ai._started["user_alice"][0] -= 61
        self.assertEqual((await self.ask()).status_code, 200)

    async def test_a_question_that_is_too_large_is_refused(self):
        await self.save()
        with patch.object(ai, "MAX_QUESTION_BYTES", 2000):
            await self.assert_problem(await self.ask(tools=[], messages=[{"role": "user", "content": "x" * 3000}]), 413, "too-big")
        self.assertEqual(self.company.asked, [])

    async def test_the_other_apps_are_not_kept_waiting(self):
        await self.save()
        picture = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + "A" * 400_000}}
        longest, is_done = 0.0, False

        async def knock():
            nonlocal longest
            while not is_done:
                start = time.monotonic()
                await asyncio.sleep(0)
                longest = max(longest, time.monotonic() - start)

        knocking = asyncio.create_task(knock())
        await asyncio.gather(*(self.ask(messages=[{"role": "user", "content": [picture] * 25}]) for _ in range(3)))
        is_done = True
        await knocking
        print(f"\n3 questions of 10 MB at once: the server was never busy for longer than {longest * 1000:.0f} ms")
        self.assertLess(longest, 1)

    async def test_the_key_and_the_photos_are_nowhere(self):
        await self.save()
        await self.show()
        await self.ask()
        for status in (401, 400, 500):
            self.company.statuses = [status] * 2
            await self.ask()
        self.company.body = f"<html>{KEY}"
        await self.ask()
        await self.ask(messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": f"http://{PICTURE}"}}]}])
        await self.call("PUT", "/ai-key", json={"key": f"{KEY} {KEY}"})
        with patch.object(settings, "R2_SECRET_ACCESS_KEY", OTHER_SECRET):
            await self.show()
        self.assertGreater(len(self.logs.lines), 20)
        stored = str([dict(row) for row in await self.rows()])
        everything = "\n".join([stored, repr(ai_keys.SavedKey(KEY, "1234", "deepseek", "m")), *self.answers, *self.logs.lines])
        for secret in (KEY, KEY[3:], base64.b64encode(KEY.encode()).decode(), SECRET, PICTURE[-16:], "private words"):
            with self.subTest(secret=secret[:8]):
                self.assertEqual([line for line in everything.split("\n") if secret in line], [])
        self.assertEqual([line for line in self.logs.lines if "It is brighter now." in line], [])
