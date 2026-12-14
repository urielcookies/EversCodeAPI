"""Portfolio contact form tests.

Run: docker compose exec web sh -c "pip install -r requirements-dev.txt && python -m pytest"

contracts/portfolio.json holds what the old Flask form replied to each input; the new
form has to reply the same way. Every test runs inside a transaction that is rolled
back, and no real email is sent.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

import apps.portfolio.routes as contact
from apps.portfolio.models import ContactSubmission
from core.config import settings
from core.database import db_url, get_db

CONTRACTS = json.loads((Path(__file__).parent / "contracts" / "portfolio.json").read_text())
VISITOR_IP = "203.0.113.9"
FORM = {
    "firstName": "Maria",
    "lastName": "Lopez",
    "email": "maria@example.com",
    "phone": "555-0100",
    "message": "Hello, I would like a website for my bakery.",
}


@pytest.fixture(autouse=True)
def safe_environment(monkeypatch):
    if make_url(db_url).host not in ("db", "localhost", "127.0.0.1"):
        pytest.exit("Refusing to run tests against a database that is not local", returncode=1)
    monkeypatch.setattr(settings, "RESEND_API_KEY", "test-key")
    monkeypatch.setattr(settings, "PORTFOLIO_CONTACT_EMAIL", "owner@example.com")


@pytest.fixture
def mailbox(monkeypatch):
    """Stands in for Resend. Set fails=True to make sending raise."""

    class Mailbox:
        sent: list = []
        fails = False

    box = Mailbox()
    box.sent = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers, json):
            if box.fails:
                raise httpx.ConnectError("Resend is down")
            box.sent.append(json)
            return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(contact.httpx, "AsyncClient", FakeClient)
    return box


# Captured before any test swaps it for the fake
RealClient = httpx.AsyncClient


@asynccontextmanager
async def rolled_back_session():
    engine = create_async_engine(db_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
    await engine.dispose()


def submit(form, path="/portfolio/contact", earlier=None):
    """Post the form and return the response plus the messages it saved."""

    async def run():
        async with rolled_back_session() as db:
            earlier_row = None
            if earlier:
                earlier_row = ContactSubmission(
                    **{
                        "name": "Earlier Visitor",
                        "email": "earlier@example.com",
                        "phone": "555-0199",
                        "message": "An earlier message",
                        "ip_address": "198.51.100.1",
                        **earlier,
                    }
                )
                db.add(earlier_row)
                await db.commit()

            existing = set((await db.execute(select(ContactSubmission.id))).scalars())

            app = FastAPI()
            app.include_router(contact.router, prefix="/portfolio")
            app.dependency_overrides[get_db] = lambda: db

            transport = httpx.ASGITransport(app=app, client=(VISITOR_IP, 1234))
            async with RealClient(transport=transport, base_url="http://test") as client:
                response = await client.post(path, data=form)

            rows = (await db.execute(select(ContactSubmission))).scalars().all()
            return response, [row for row in rows if row.id not in existing]

    return asyncio.run(run())


@pytest.mark.parametrize("case", CONTRACTS, ids=lambda case: case["case"])
def test_replies_like_the_old_form(case, mailbox):
    mailbox.fails = case["email_fails"]
    path = "/portfolio/contact/" if case["path"].endswith("/") else "/portfolio/contact"
    earlier = {"email": case["form"]["email"].lower()} if case["recent_submission"] else None

    response, saved = submit(case["form"], path, earlier)

    assert response.status_code == case["status"]
    assert response.text.strip() == case["body"].strip()
    assert len(mailbox.sent) == case["emails_sent"]
    assert [
        {"name": s.name, "email": s.email, "phone": s.phone, "message": s.message} for s in saved
    ] == case["stored"]


def test_reply_goes_to_the_visitor(mailbox):
    submit(FORM)
    assert mailbox.sent[0]["reply_to"] == "maria@example.com"
    assert mailbox.sent[0]["to"] == ["owner@example.com"]


def test_malformed_address_still_notifies_the_owner(mailbox):
    submit({**FORM, "email": "notanemail"})
    assert len(mailbox.sent) == 1
    assert "reply_to" not in mailbox.sent[0]


def test_visitor_text_is_never_run_or_rendered(mailbox):
    name = {"firstName": "{{config}}", "lastName": "<b>Lopez</b>"}
    response, _ = submit({**FORM, **name}, earlier={"email": FORM["email"]})
    assert "{{config}} &lt;b&gt;Lopez&lt;/b&gt;" in response.text

    submit({**FORM, "message": "Hello <img src=x> my friend"})
    assert "<img" not in mailbox.sent[0]["html"]


def test_limit_applies_to_the_same_ip(mailbox):
    response, saved = submit(FORM, earlier={"ip_address": VISITOR_IP})
    assert "Too Many Requests" in response.text
    assert saved == []


def test_limit_ends_after_24_hours(mailbox):
    yesterday = datetime.utcnow() - timedelta(hours=25)
    response, saved = submit(FORM, earlier={"email": FORM["email"], "created_at": yesterday})
    assert "Thank You!" in response.text
    assert len(saved) == 1
