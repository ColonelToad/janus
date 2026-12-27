#!/usr/bin/env python3
"""Check the static GitHub Pages site without network access or third-party deps.

Validates local links/assets, fragments, image alt text, basic page metadata,
SVG well-formedness and absence of draft placeholders. Run from repo root.
"""

from __future__ import annotations

import posixpath
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
PLACEHOLDERS = re.compile(r"\[(?:CONFIRM|PENDING|FILL|TODO)|PLACEHOLDER", re.I)


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.duplicate_ids: list[str] = []
        self.refs: list[tuple[str, str]] = []  # (tag, ref)
        self.images: list[tuple[str, bool]] = []  # (src, has alt)
        self.tags: set[str] = set()
        self.h1_count = 0
        self.meta_desc = False
        self.has_title = False
        self.html_lang = False
        self._in_title = False
        self.title_text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag)
        a = {name: (value or "") for name, value in attrs}
        if tag == "html" and a.get("lang"):
            self.html_lang = True
        if tag == "title":
            self.has_title = True
            self._in_title = True
        if tag == "h1":
            self.h1_count += 1
        if tag == "meta" and a.get("name", "").lower() == "description" and a.get("content"):
            self.meta_desc = True
        if a.get("id"):
            if a["id"] in self.ids:
                self.duplicate_ids.append(a["id"])
            self.ids.add(a["id"])
        for attr in ("href", "src"):
            if a.get(attr):
                self.refs.append((tag, a[attr]))
        if a.get("srcset"):
            for candidate in a["srcset"].split(","):
                url = candidate.strip().split()
                if url:
                    self.refs.append((tag, url[0]))
        if tag == "img":
            self.images.append((a.get("src", ""), "alt" in a))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_text += data


def parse_page(path: Path) -> PageParser:
    parser = PageParser()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.close()
    return parser


def local_target(page_rel: str, ref: str) -> tuple[str | None, str]:
    """Return (site-relative file path, fragment) or (None, '') if external."""
    split = urlsplit(ref)
    if split.scheme or split.netloc or ref.startswith("//"):
        return None, ""
    path = split.path
    fragment = split.fragment
    if not path:
        return page_rel, fragment
    if path.startswith("/"):
        raise ValueError(f"root-relative link not portable to project Pages: {ref!r}")
    base = posixpath.dirname(page_rel)
    target = posixpath.normpath(posixpath.join(base, path))
    if target in (".", ""):
        target = "index.html"
    elif path.endswith("/"):
        target = posixpath.join(target, "index.html")
    if target.startswith("../") or target == "..":
        raise ValueError(f"link escapes site root: {ref!r}")
    return target, fragment


def main() -> int:
    errors: list[str] = []
    if not SITE.is_dir():
        print("site/ directory is missing", file=sys.stderr)
        return 1

    html_pages = sorted(SITE.rglob("*.html"))
    pages: dict[str, PageParser] = {}
    for page in html_pages:
        rel = page.relative_to(SITE).as_posix()
        try:
            pages[rel] = parse_page(page)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{rel}: could not parse HTML: {exc}")

    if "index.html" not in pages:
        errors.append("index.html is required at the site root")
    if "viewer/index.html" not in pages:
        errors.append("viewer/index.html is required")

    for name in ("tinytapeout.oas", "gds_render.png", "assets/site.css", "assets/site.js",
                 "assets/favicon.svg", "assets/die-render-1000.jpg",
                 "assets/die-render-1800.jpg", "assets/die-sram-detail.jpg",
                 "assets/die-logic-detail.jpg", "assets/handoff-cadence.svg",
                 "assets/plate-uart.svg", "assets/plate-spi.svg", "assets/plate-i2c.svg",
                 "assets/fonts/bricolage-grotesque-latin.woff2",
                 "assets/fonts/instrument-sans-latin.woff2",
                 "assets/fonts/instrument-sans-italic-latin.woff2",
                 "assets/fonts/spline-sans-mono-latin.woff2",
                 "assets/fonts/OFL-BricolageGrotesque.txt",
                 "assets/fonts/OFL-InstrumentSans.txt",
                 "assets/fonts/OFL-SplineSansMono.txt"):
        if not (SITE / name).is_file():
            errors.append(f"missing required site file: {name}")
        elif (SITE / name).stat().st_size == 0:
            errors.append(f"empty site file: {name}")

    for rel, page in pages.items():
        raw = (SITE / rel).read_text(encoding="utf-8")
        if PLACEHOLDERS.search(raw):
            errors.append(f"{rel}: leftover placeholder text")
        if page.duplicate_ids:
            errors.append(f"{rel}: duplicate ids: {sorted(set(page.duplicate_ids))}")
        if not page.html_lang:
            errors.append(f"{rel}: missing <html lang>")
        if not page.has_title or not page.title_text.strip():
            errors.append(f"{rel}: missing <title>")
        if "main" not in page.tags:
            errors.append(f"{rel}: missing <main> landmark")
        for src, has_alt in page.images:
            if not has_alt:
                errors.append(f"{rel}: <img src={src!r}> missing alt attribute")
            if not src:
                errors.append(f"{rel}: <img> missing src")

        if rel == "index.html":
            if page.h1_count != 1:
                errors.append(f"{rel}: expected exactly one <h1>, found {page.h1_count}")
            if not page.meta_desc:
                errors.append(f"{rel}: missing meta description")
            if 'name="viewport"' not in raw:
                errors.append(f"{rel}: missing viewport meta")
            if 'class="skip-link" href="#main"' not in raw:
                errors.append(f"{rel}: missing skip link to #main")

        for tag, ref in page.refs:
            try:
                target, fragment = local_target(rel, ref)
            except ValueError as exc:
                errors.append(f"{rel}: {exc}")
                continue
            if target is None:
                continue
            candidate = SITE / target
            if candidate.is_dir():
                candidate = candidate / "index.html"
                target = candidate.relative_to(SITE).as_posix()
            if not candidate.is_file():
                errors.append(f"{rel}: broken {tag} reference {ref!r} -> {target}")
                continue
            if fragment and target in pages and fragment not in pages[target].ids:
                errors.append(f"{rel}: missing fragment #{fragment} in {target}")

    for svg in sorted(SITE.rglob("*.svg")):
        try:
            ET.parse(svg)
        except ET.ParseError as exc:
            errors.append(f"{svg.relative_to(SITE)}: invalid SVG XML: {exc}")

    viewer = (SITE / "viewer/index.html").read_text(encoding="utf-8")
    if "tinytapeout.oas" not in viewer or "gds-viewer.tinytapeout.com" not in viewer:
        errors.append("viewer/index.html: expected Tiny Tapeout viewer redirect for tinytapeout.oas")

    if errors:
        print(f"site check failed ({len(errors)} error{'s' if len(errors) != 1 else ''}):")
        for error in errors:
            print(f"  - {error}")
        return 1

    print(f"site check passed: {len(pages)} HTML pages, {len(list(SITE.rglob('*.svg')))} SVGs, all local links and assets resolve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
