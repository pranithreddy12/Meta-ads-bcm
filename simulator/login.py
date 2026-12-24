"""The fake of Facebook Login for Business."""

from urllib.parse import urlencode

from core.vault import Secret


class SimulatedLogin:
    def __init__(self) -> None:
        self.pages_granted = [{"id": "1", "name": "Test Page"}]
        self.subscribed: list[str] = []

    def url(self, redirect_uri: str, state: str) -> str:
        return f"{redirect_uri}?" + urlencode({"code": "simulated", "state": state})

    async def exchange(self, code: str, redirect_uri: str) -> Secret:
        return Secret("sim")

    async def pages(self, token: Secret) -> list[dict[str, str]]:
        return list(self.pages_granted)

    async def subscribe(self, token: Secret, page_id: str) -> None:
        self.subscribed.append(page_id)
