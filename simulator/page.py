"""A fake Facebook Page: takes a post and gives back an id."""

from typing import Any
from uuid import uuid4


class SimulatedPage:
    def __init__(self) -> None:
        self.posts: list[tuple[str, str]] = []
        self.videos: list[bytes] = []
        self.inbox: list[dict[str, Any]] = []

    async def engagement(self, page_id: str, post_id: str) -> tuple[int, int]:
        return 0, 0

    async def conversations(self, page_id: str) -> list[dict[str, Any]]:
        return self.inbox

    async def publish(self, page_id: str, body: str, video: bytes | None = None) -> str:
        if video is not None:
            self.videos.append(video)
        self.posts.append((page_id, body))
        return f"sim_{uuid4().hex}"
