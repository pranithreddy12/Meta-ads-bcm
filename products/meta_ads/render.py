"""Ad images from HTML, so the words in them are exactly the words checked.

Uses an installed Chromium browser headless (RENDER_BROWSER, else Edge or Chromium).
"""

import asyncio
import base64
import os
import shutil
import tempfile
from html import escape
from pathlib import Path
from string import Template

from pydantic import BaseModel, Field

SIZE = 1080
TEMPLATE = Path(__file__).parent / "templates" / "square.html"
COLOUR = r"^#[0-9a-fA-F]{6}$"


class BrandKit(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    background: str = Field(pattern=COLOUR)
    text: str = Field(pattern=COLOUR)
    accent: str = Field(pattern=COLOUR)


def _img(picture: tuple[bytes, str], css: str = "") -> str:
    data, kind = picture
    name = f' class="{css}"' if css else ""
    return f'<img{name} alt="" src="data:{kind};base64,{base64.b64encode(data).decode()}">'


def sheet(photos: list[tuple[bytes, str]]) -> str:
    """Up to nine photos, numbered from 1, on one square: what the writer chooses from."""
    cells = "".join(f"<figure>{_img(p)}<b>{n}</b></figure>" for n, p in enumerate(photos, 1))
    return Template(TEMPLATE.with_name("sheet.html").read_text("utf-8")).substitute(cells=cells)


def html(
    brand: BrandKit,
    headline: str,
    subline: str,
    logo: tuple[bytes, str] | None,
    photo: tuple[bytes, str] | None = None,
) -> str:
    image = _img(logo) if logo else ""
    return Template(TEMPLATE.read_text("utf-8")).substitute(
        brand.model_dump(exclude={"name"}),
        name=escape(brand.name),
        headline=escape(headline),
        subline=escape(subline),
        logo=image,
        photo=_img(photo, "photo") if photo else "",
    )


def browser() -> str:
    found = (
        os.environ.get("RENDER_BROWSER")
        or shutil.which("msedge")
        or shutil.which("chromium")
        or shutil.which("google-chrome")
    )
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if found:
        return found
    if edge.exists():
        return str(edge)
    raise RuntimeError("no browser to render with: set RENDER_BROWSER")


def png_size(data: bytes) -> tuple[int, int]:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG")
    return int.from_bytes(data[16:20]), int.from_bytes(data[20:24])


async def render(page: str) -> bytes:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        source, out = Path(folder, "ad.html"), Path(folder, "ad.png")
        source.write_text(page, "utf-8")  # noqa: ASYNC240 - a few KB
        process = await asyncio.create_subprocess_exec(
            browser(),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--user-data-dir={Path(folder, 'profile')}",
            f"--window-size={SIZE},{SIZE}",
            f"--screenshot={out}",
            source.as_uri(),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(process.wait(), 60)
        finally:
            if process.returncode is None:
                process.kill()
        data = out.read_bytes()  # noqa: ASYNC240 - one image
    if png_size(data) != (SIZE, SIZE):
        raise ValueError(f"rendered {png_size(data)}, expected {SIZE}x{SIZE}")
    return data
