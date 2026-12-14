"""
Portfolio — copy old contact messages from PocketBase into Postgres

Run: python scripts/import_portfolio_messages.py https://your-pocketbase-host          (count only)
     python scripts/import_portfolio_messages.py https://your-pocketbase-host --save   (copy them)

Writes to whichever database DATABASE_URL points at. Safe to run twice: each message
gets an ID derived from its PocketBase ID, and ones already copied are skipped.
"""
import argparse
import asyncio
import sys
import uuid
from datetime import datetime
from pathlib import Path

# Allow imports from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url

from apps.portfolio.models import ContactSubmission
from core.database import AsyncSessionLocal, db_url, engine


def to_row(record: dict) -> dict:
    return {
        "id": uuid.uuid5(uuid.NAMESPACE_URL, f"pocketbase/portfolio_contactform/{record['id']}"),
        "name": record["name"],
        "email": record["email"],
        "phone": record["phone"],
        "message": record["message"],
        "ip_address": record["ip_address"],
        "created_at": datetime.fromisoformat(record["created"]).replace(tzinfo=None),
    }


async def fetch_messages(base_url: str) -> list[dict]:
    records, page, total_pages = [], 1, 1
    async with httpx.AsyncClient(timeout=30) as client:
        while page <= total_pages:
            response = await client.get(
                f"{base_url.rstrip('/')}/api/collections/portfolio_contactform/records",
                params={"page": page, "perPage": 200, "sort": "created"},
            )
            response.raise_for_status()
            body = response.json()
            records += body["items"]
            total_pages = body["totalPages"]
            page += 1
    return records


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pocketbase_url")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()

    engine.echo = False
    rows = [to_row(record) for record in await fetch_messages(args.pocketbase_url)]
    print(f"Found {len(rows)} messages in PocketBase")
    print(f"Database: {make_url(db_url).host}")

    if not args.save:
        print("Nothing copied. Add --save to copy them.")
    elif rows:
        async with AsyncSessionLocal() as db:
            result = await db.execute(
                insert(ContactSubmission)
                .values(rows)
                .on_conflict_do_nothing(index_elements=["id"])
                .returning(ContactSubmission.id)
            )
            copied = len(result.all())
            await db.commit()
        print(f"Copied {copied}, already there {len(rows) - copied}")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
