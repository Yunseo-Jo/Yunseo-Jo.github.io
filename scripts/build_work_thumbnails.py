from __future__ import annotations

import argparse
import hashlib
import io
import re
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageOps


EDGE = 1280
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
OUTPUT_DIR = "generated-work-thumbnails"
ATTRIBUTE = re.compile(r"""([^\s=/>]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s>]+))?""")


def encode_thumbnail(source: Path) -> bytes | None:
    with Image.open(source) as opened:
        if getattr(opened, "n_frames", 1) != 1:
            return None
        image = ImageOps.exif_transpose(opened)
        profile = opened.info.get("icc_profile") or b""
        if image.mode not in {"RGB", "RGBA", "P"} and profile:
            return None
        transparent = image.mode in {"LA", "RGBA"} or "transparency" in image.info
        image = image.convert("RGBA" if transparent else "RGB")
        image.thumbnail((EDGE, EDGE), Image.Resampling.LANCZOS)
        data = io.BytesIO()
        image.save(data, "WEBP", quality=93, method=6, icc_profile=profile)
        return data.getvalue()


class GridImages(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=False)
        self.in_work_link = False
        self.line_offsets = [0]
        self.tags: list[tuple[int, str]] = []
        for newline in re.finditer("\n", html):
            self.line_offsets.append(newline.end())
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.in_work_link = "work-image" in (attrs.get("class") or "").split()
        if tag == "img" and self.in_work_link and not {"srcset", "data-srcset"} & attrs.keys():
            line, column = self.getpos()
            self.tags.append((self.line_offsets[line - 1] + column, self.get_starttag_text()))

    def handle_endtag(self, tag):
        if tag == "a":
            self.in_work_link = False


def build(site: Path) -> None:
    index = site / "index.html"
    html = index.read_bytes().decode("utf-8")
    images = (site / "images").resolve()
    output = site / OUTPUT_DIR
    converted: dict[Path, str | None] = {}
    before = after = 0

    def thumbnail_url(value: str) -> str | None:
        nonlocal before, after
        try:
            parts = urlsplit(value)
        except ValueError:
            return None
        if parts.scheme or parts.netloc or not parts.path.lstrip("/").removeprefix("./").startswith("images/"):
            return None
        source = (site / unquote(parts.path).lstrip("/")).resolve()
        if not source.is_relative_to(images) or source.suffix.lower() not in EXTENSIONS:
            return None
        if source in converted:
            return converted[source]
        converted[source] = None
        try:
            size = source.stat().st_size
            data = encode_thumbnail(source)
            if data is None or len(data) >= size:
                return None
        except (OSError, ValueError, Image.DecompressionBombError):
            print(f"Keeping existing URL: {value}")
            return None
        name = hashlib.sha256(data).hexdigest()[:24] + ".webp"
        output.mkdir(exist_ok=True)
        (output / name).write_bytes(data)
        before += size
        after += len(data)
        converted[source] = f"{OUTPUT_DIR}/{name}"
        return converted[source]

    edits = []
    # Parse the document for scope, then patch only src attribute values.
    for offset, tag in GridImages(html).tags:
        for attr in ATTRIBUTE.finditer(tag, 4):
            name, value = attr.groups()
            if name.lower() not in {"src", "data-src"} or not value:
                continue
            original_url = unescape(value[1:-1] if value[0] in "\"'" else value)
            url = thumbnail_url(original_url)
            if url:
                start, end = attr.span(2)
                edits.append((offset + start, offset + end, f'"{url}"'))
    for start, end, value in reversed(edits):
        html = html[:start] + value + html[end:]
    if edits:
        index.write_bytes(html.encode("utf-8"))
    print(f"{sum(bool(url) for url in converted.values())} work thumbnails: {before:,} -> {after:,} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Optimize Work grid images in a staged Pages site.")
    parser.add_argument("site", type=Path)
    build(parser.parse_args().site.resolve())
