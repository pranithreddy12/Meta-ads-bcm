"""Publishes a text or video post to a Facebook Page. Meta's Pages API, "posts" and "getting
started", read 2026-12-29; Video API "publishing" (upload a file, then publish its handle), read
2026-12-30.

Not verified until a real video: that the publish step takes graph.facebook.com (the guide's
example uses graph-video, its overview says that host is deprecated).

Not verified until a real post: that the stored token may ask for the Page's own token with
GET /{page-id}?fields=access_token (the docs show /{user-id}/accounts with a person's token).
"""

import os
from typing import Any

import httpx

from core.vault import Secret
from products.meta_ads.meta.graph import GRAPH, Graph


class PostRefused(Exception):
    """Certainly not published."""


class PostUnknown(Exception):
    """It may be on the Page. Never send it again without looking."""


class LivePage:
    def __init__(self, token: Secret, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.token, self.transport = token, transport

    async def _upload(self, video: bytes) -> str:
        """A handle for the file. Nothing is on any Page yet, so every failure is a refusal."""
        app_id = os.environ.get("META_APP_ID", "")
        if not app_id.isdigit():
            raise PostRefused("video posting needs META_APP_ID")
        token = self.token.reveal()
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=300) as client:
                started = await client.post(
                    f"{GRAPH}/{app_id}/uploads",
                    params={
                        "file_name": "reel.mp4",
                        "file_length": str(len(video)),
                        "file_type": "video/mp4",
                    },
                    headers={"Authorization": f"Bearer {token}"},
                )
                started.raise_for_status()
                session = str(started.json()["id"])
                if not session.startswith("upload:") or "/" in session:
                    raise ValueError("not an upload session")
                sent = await client.post(
                    f"{GRAPH}/{session}",
                    content=video,
                    headers={"Authorization": f"OAuth {token}", "file_offset": "0"},
                )
                sent.raise_for_status()
                return str(sent.json()["h"])
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise PostRefused("Meta did not take the video file") from error

    async def engagement(self, page_id: str, post_id: str) -> tuple[int, int]:
        """(reactions, comments) of one post or video. Graph API "reactions" and "comments"
        edges, read 2026-12-30; which permission they need is unverified until a real post."""
        if not page_id.isdigit() or not post_id.replace("_", "").isdigit():
            raise ValueError("not a Meta object id")
        graph = Graph(self.transport)
        page = await graph.get(self.token, page_id, fields="access_token")
        token = Secret(page["access_token"])
        found = []
        for edge in ("reactions", "comments"):
            data = await graph.get(token, f"{post_id}/{edge}", summary="total_count", limit="0")
            found.append(int(data["summary"]["total_count"]))
        return found[0], found[1]

    async def conversations(self, page_id: str) -> list[dict[str, Any]]:
        """The latest Messenger conversations, each with its last few messages, newest first.
        Messenger Platform "conversations", read 2026-12-30: needs pages_messaging and
        pages_manage_metadata. Asking for the messages in the same call is unverified."""
        if not page_id.isdigit():
            raise ValueError("not a Meta object id")
        graph = Graph(self.transport)
        page = await graph.get(self.token, page_id, fields="access_token")
        data = await graph.get(
            Secret(page["access_token"]),
            f"{page_id}/conversations",
            platform="messenger",
            limit="25",
            fields="updated_time,messages.limit(5){message,from,created_time}",
        )
        return [
            {
                "updated_at": c["updated_time"],
                "messages": [
                    {
                        "text": m.get("message", ""),
                        "from_you": m.get("from", {}).get("id") == page_id,
                        "at": m["created_time"],
                    }
                    for m in c.get("messages", {}).get("data", [])
                ],
            }
            for c in data["data"]
        ]

    async def publish(self, page_id: str, body: str, video: bytes | None = None) -> str:
        if not page_id.isdigit():  # it goes into the URL path
            raise ValueError("not a Meta object id")
        try:
            page = await Graph(self.transport).get(self.token, page_id, fields="access_token")
            page_token = page["access_token"]
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise PostRefused("Meta gave no access to the Page. Reconnect Facebook") from error
        edge, data = "feed", {"message": body}
        if video is not None:
            handle = await self._upload(video)
            edge = "videos"
            data = {"description": body, "fbuploader_video_file_chunk": handle}
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=60) as client:
                response = await client.post(
                    f"{GRAPH}/{page_id}/{edge}",
                    data=data,
                    headers={"Authorization": f"Bearer {page_token}"},
                )
        except httpx.ConnectError as error:  # nothing left this machine
            raise PostRefused("could not reach Meta") from error
        except httpx.HTTPError as error:
            raise PostUnknown("Meta did not answer") from error
        if 400 <= response.status_code < 500:
            raise PostRefused(f"Meta refused the post ({response.status_code})")
        try:
            response.raise_for_status()
            return str(response.json()["id"])
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise PostUnknown("Meta's answer could not be read") from error
