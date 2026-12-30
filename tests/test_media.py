"""The client's photos and clips. Who else can reach them is in test_isolation."""

from uuid import UUID

import pytest
from httpx import AsyncClient

from apps.api import main
from core import storage
from tests.conftest import MemoryStore
from tests.test_api import auth, client, make_tenant  # noqa: F401

PHOTO = b"\x89PNG\r\n\x1a\n" + b"photo"
CLIP = b"\x00\x00\x00\x18ftypmp42" + b"clip"


def test_the_bytes_decide_what_a_file_is() -> None:
    assert storage.media_type(CLIP) == "video/mp4"
    assert storage.media_type(b"\x00\x00\x00\x18ftypheic") is None
    assert storage.media_type(b"<html>") is None


async def test_upload_view_and_delete(
    client: AsyncClient,  # noqa: F811
    files: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = await make_tenant(client, "owner", "Cafe")
    url = f"/tenants/{tenant}/media"

    async def put(data: bytes, query: str = "?rights=true&name=a.png") -> tuple[int, str]:
        reply = await client.put(url + query, content=data, headers=auth("owner"))
        return reply.status_code, str(reply.json().get("id", ""))

    assert (await put(PHOTO, ""))[0] == 422  # no rights confirmed
    assert (await put(b"MZ not a photo"))[0] == 415
    status, photo = await put(PHOTO)
    assert status == 201
    assert (await put(PHOTO))[1] == photo  # the same file again is not a second copy
    assert (await put(CLIP, "?rights=true&name=b.mp4"))[0] == 201

    listed = (await client.get(url, headers=auth("owner"))).json()
    assert sorted(i["kind"] for i in listed) == ["clip", "photo"]
    got = await client.get(f"{url}/{photo}", headers=auth("owner"))
    assert got.content == PHOTO and got.headers["content-type"] == "image/png"
    assert all(UUID(key.split("/")[0]) == UUID(tenant) for key in files.files)

    reply = await client.delete(f"{url}/{photo}", headers=auth("owner"))
    assert reply.status_code == 204 and PHOTO not in files.files.values()
    assert (await client.get(f"{url}/{photo}", headers=auth("owner"))).status_code == 404

    monkeypatch.setattr(main, "MEDIA_LIMITS", {"photo": 4, "clip": 4})
    assert (await put(PHOTO))[0] == 413
