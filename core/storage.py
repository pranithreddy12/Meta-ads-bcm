"""S3-compatible file storage. Every key starts with the tenant id, so deletion is by prefix."""

import asyncio
import os
from functools import lru_cache
from typing import Any, Protocol
from uuid import UUID

import boto3  # type: ignore[import-untyped]
from botocore.exceptions import ClientError  # type: ignore[import-untyped]


class Store(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def delete_prefix(self, prefix: str) -> None: ...


class S3Store:
    def __init__(self) -> None:
        self.bucket = os.environ.get("STORAGE_BUCKET", "platform")
        self.client: Any = boto3.client(
            "s3",
            endpoint_url=os.environ.get("STORAGE_URL", "http://127.0.0.1:9000"),
            aws_access_key_id=os.environ.get("STORAGE_USER", "platform"),
            aws_secret_access_key=os.environ["STORAGE_PASSWORD"],
            region_name=os.environ.get("STORAGE_REGION", "us-east-1"),
        )

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        def go() -> None:
            args = {"Bucket": self.bucket, "Key": key, "Body": data, "ContentType": content_type}
            try:
                self.client.put_object(**args)
            except ClientError as error:
                if error.response["Error"]["Code"] != "NoSuchBucket":
                    raise
                self.client.create_bucket(Bucket=self.bucket)
                self.client.put_object(**args)

        await asyncio.to_thread(go)

    async def get(self, key: str) -> bytes:
        def go() -> bytes:
            body: bytes = self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
            return body

        return await asyncio.to_thread(go)

    async def delete_prefix(self, prefix: str) -> None:
        def go() -> None:
            try:
                for page in self.client.get_paginator("list_objects_v2").paginate(
                    Bucket=self.bucket, Prefix=prefix
                ):
                    for item in page.get("Contents", []):
                        self.client.delete_object(Bucket=self.bucket, Key=item["Key"])
            except ClientError as error:
                if error.response["Error"]["Code"] != "NoSuchBucket":
                    raise

        await asyncio.to_thread(go)


override: Store | None = None


@lru_cache
def _s3() -> S3Store:
    return S3Store()


def store() -> Store:
    return override or _s3()


def tenant_key(tenant_id: UUID, *parts: str) -> str:
    return "/".join((str(tenant_id), *parts))


def media_type(data: bytes) -> str | None:
    """A photo or clip we accept, judged by its first bytes and not by its name."""
    if image := image_type(data):
        return image
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if data[4:8] == b"ftyp":  # HEIC and AVIF stills use the same box
        brand = data[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif"):
            return None
        return "video/quicktime" if brand == b"qt  " else "video/mp4"
    return None


def image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return "image/jpeg" if data.startswith(b"\xff\xd8\xff") else None
