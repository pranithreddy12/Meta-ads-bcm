"""Read a client's website. The address and the content are both untrusted."""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3
NAT64 = ipaddress.ip_network("64:ff9b::/96")

Resolver = Callable[[str, int], Awaitable[list[str]]]


class Blocked(ValueError):
    pass


async def resolve(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(item[4][0]) for item in found]


def public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in NAT64:
            return False
    return ip.is_global and not ip.is_multicast


async def fetch(
    url: str,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver = resolve,
) -> tuple[str, str]:
    """(final URL, page). Only public addresses, checked on every redirect.

    The connection goes to the address that was checked, so a DNS answer cannot change
    between the check and the request.
    """
    async with httpx.AsyncClient(transport=transport, timeout=10, trust_env=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            try:
                target = httpx.URL(url)
            except httpx.InvalidURL as error:
                raise Blocked("not a web address") from error
            if target.scheme not in ("http", "https") or not target.host or target.userinfo:
                raise Blocked("only plain http and https addresses")
            if target.port not in (None, 80, 443):
                raise Blocked("only ports 80 and 443")
            port = target.port or (443 if target.scheme == "https" else 80)
            try:
                addresses = await resolver(target.host, port)
            except OSError as error:
                raise Blocked("the address does not resolve") from error
            if not addresses or not all(public(a) for a in addresses):
                raise Blocked("that address is not on the public internet")
            request = client.build_request(
                "GET",
                target.copy_with(host=addresses[0]),
                headers={"Host": target.netloc.decode(), "Accept": "text/html"},
                extensions={"sni_hostname": target.host},
            )
            response = await client.send(request, stream=True)
            try:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                response.raise_for_status()
                if "text/html" not in response.headers.get("content-type", ""):
                    raise Blocked("not a web page")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break  # the start of a page is enough to describe a business
                return url, bytes(body[:MAX_BYTES]).decode(response.encoding or "utf-8", "replace")
            finally:
                await response.aclose()
    raise Blocked("too many redirects")


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.hidden += 1
        found = dict(attrs)
        if tag == "meta" and found.get("name") == "description" and found.get("content"):
            self.parts.append(str(found["content"]))

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self.hidden:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden and data.strip():
            self.parts.append(data)


def visible_text(page: str, limit: int = 20_000) -> str:
    parser = _Text()
    parser.feed(page)
    return " ".join(" ".join(parser.parts).split())[:limit]
