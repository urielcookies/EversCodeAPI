"""
Cloudflare R2 file storage. R2 is S3-compatible, so boto3 works.

boto3 blocks, so every call runs in a thread to keep the server responsive.
"""

import asyncio
from functools import lru_cache

import boto3
from botocore.config import Config

from core.config import settings

# The most objects one delete request accepts
DELETE_BATCH_SIZE = 1000


@lru_cache
def get_r2_client():
    return boto3.client(
        "s3",
        endpoint_url=f"https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
        region_name="auto",  # Required by Cloudflare R2
        # A connection left idle can die without a word, and the default waits a minute on it before trying another
        config=Config(
            connect_timeout=5,
            read_timeout=15,
            retries={"mode": "standard", "max_attempts": 4},
            tcp_keepalive=True,
        ),
    )


async def upload_file(bucket: str, key: str, data: bytes, content_type: str) -> None:
    client = get_r2_client()
    await asyncio.to_thread(client.put_object, Bucket=bucket, Key=key, Body=data, ContentType=content_type)


async def delete_files(bucket: str, keys: list[str]) -> None:
    client = get_r2_client()
    for start in range(0, len(keys), DELETE_BATCH_SIZE):
        batch = [{"Key": key} for key in keys[start:start + DELETE_BATCH_SIZE]]
        response = await asyncio.to_thread(client.delete_objects, Bucket=bucket, Delete={"Objects": batch})
        # A failed delete does not raise by itself
        errors = response.get("Errors")
        if errors:
            raise RuntimeError(f"R2 could not delete {len(errors)} of {len(batch)} files")
