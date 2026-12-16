"""
EversVoz — copy users and credits from the Supabase export into Clerk and Postgres

Run: python scripts/import_eversvoz_users.py export.csv          (practice: changes nothing)
     python scripts/import_eversvoz_users.py export.csv --save   (copy them)

Uses DATABASE_URL and EVERSVOZ_CLERK_SECRET_KEY. Safe to run again with a newer export:
users already in Clerk are reused, newer credits win, and accounts deleted since the
last run stay deleted. Prints counts only, never emails or passwords.
"""
import argparse
import asyncio
import csv
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

# Allow imports from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from apps.eversvoz.accounts import CLERK_API_URL
from apps.eversvoz.models import EversVozArchivedUser, EversVozUsage
from core.config import settings
from core.database import AsyncSessionLocal, db_url, engine


def read_export(path: str) -> dict[str, list[dict]]:
    rows: dict[str, list[dict]] = {"user": [], "usage": [], "archived": [], "counts": []}
    with open(path, newline="", encoding="utf-8") as file:
        for line in csv.DictReader(file):
            rows[line["source"]].append(json.loads(line["data"]))

    expected = rows.pop("counts")[0]
    found = {source: len(items) for source, items in rows.items()}
    if found != expected:
        sys.exit(f"The export is incomplete: expected {expected}, found {found}")
    return rows


def can_import(user: dict) -> bool:
    return bool(
        user["email"]
        and user["encrypted_password"]
        and user["email_confirmed_at"]
        and not user["banned_until"]
        and not user["deleted_at"]
    )


def parse_date(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def credits(row: dict) -> dict:
    return {
        "email": row["email"].lower(),
        "tier_type": row["tier_type"] or "FREE_TIER",
        "monthly_request_count": row["monthly_request_count"] or 0,
        "total_request_count": row["total_request_count"] or 0,
        "reset_monthly_requests_date": parse_date(row["reset_monthly_requests_date"]),
    }


async def find_clerk_id(client: httpx.AsyncClient, email: str) -> str | None:
    response = await client.get("/users", params={"email_address": email})
    response.raise_for_status()
    body = response.json()
    users = body if isinstance(body, list) else body["data"]
    return users[0]["id"] if users else None


async def create_clerk_user(client: httpx.AsyncClient, user: dict) -> str:
    response = await client.post(
        "/users",
        json={
            "external_id": user["id"],
            "email_address": [user["email"].lower()],
            "password_digest": user["encrypted_password"],
            "password_hasher": "bcrypt",
            "created_at": user["created_at"],
        },
    )
    if response.is_error:
        codes = [error.get("code") for error in response.json().get("errors", [])]
        sys.exit(f"Clerk refused a user ({response.status_code}: {codes}). Fix it and run this again.")
    return response.json()["id"]


async def save_usage(db: AsyncSession, clerk_user_id: str, user: dict, usage: dict | None) -> None:
    if usage:
        values = {
            **credits(usage),
            "created_at": parse_date(usage["created_at"]),
            "updated_at": parse_date(usage["updated_at"] or usage["created_at"]),
        }
    else:
        created_at = parse_date(user["created_at"])
        values = {"email": user["email"].lower(), "created_at": created_at, "updated_at": created_at}

    statement = insert(EversVozUsage).values(clerk_user_id=clerk_user_id, **values)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=["email"],
            set_={column: statement.excluded[column] for column in (*values, "clerk_user_id")},
            where=statement.excluded.updated_at > EversVozUsage.updated_at,
        )
    )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("export")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()

    engine.echo = False
    key = settings.EVERSVOZ_CLERK_SECRET_KEY
    if not key:
        sys.exit("EVERSVOZ_CLERK_SECRET_KEY is not set")

    rows = read_export(args.export)
    usage_by_user = {row["user_id"]: row for row in rows["usage"]}
    print(f"Export: {len(rows['user'])} users, {len(rows['usage'])} credit rows, {len(rows['archived'])} archived")
    print(f"Clerk: {'PRODUCTION' if key.startswith('sk_live_') else 'development'}")
    print(f"Database: {make_url(db_url).host}")

    result: Counter = Counter()
    headers = {"Authorization": f"Bearer {key}"}
    async with (
        httpx.AsyncClient(base_url=CLERK_API_URL, headers=headers, timeout=30) as client,
        AsyncSessionLocal() as db,
    ):
        deleted_emails = set(await db.scalars(select(EversVozArchivedUser.email)))

        for user in rows["user"]:
            if not can_import(user):
                result["skipped (unconfirmed, banned or deleted)"] += 1
                continue
            if user["email"].lower() in deleted_emails:
                result["skipped (account deleted in the new backend)"] += 1
                continue

            clerk_user_id = await find_clerk_id(client, user["email"].lower())
            result["already in Clerk" if clerk_user_id else "new in Clerk"] += 1
            if args.save:
                clerk_user_id = clerk_user_id or await create_clerk_user(client, user)
                await save_usage(db, clerk_user_id, user, usage_by_user.get(user["id"]))
                # One at a time, so a failure halfway keeps what is done
                await db.commit()

        current_emails = set(await db.scalars(select(EversVozUsage.email)))
        for row in rows["archived"]:
            if row["email"].lower() in current_emails:
                result["archived skipped (signed up again)"] += 1
                continue
            result["archived"] += 1
            if args.save:
                # This column has no time zone in Supabase; it is UTC
                created_at = datetime.fromisoformat(f"{row['created_at']}+00:00")
                await db.execute(
                    insert(EversVozArchivedUser)
                    .values(**credits(row), phone=row["phone"], created_at=created_at)
                    .on_conflict_do_nothing(index_elements=["email"])
                )
                await db.commit()

    for label, count in result.items():
        print(f"  {label}: {count}")
    print("Saved." if args.save else "Practice run: nothing was changed. Add --save to copy them.")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
