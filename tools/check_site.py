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
MIN_FONT_PX = 11.0
MAX_SITE_BYTES = 6_000_000

# Facts that must not regress to an earlier hardening run, timing table, or test count.
STALE_SITE_PATTERNS = {
    r"8f7c894": "old RTL commit hash",
    r"50667495627": "old GDS workflow run",
    r"51843743350": "old test CI run",
    r"51844144562": "old test CI run",
    r"21,275": "old standard-cell count",
    r"43\.4%": "old placement utilization",
    r"\+9\.11": "old slow setup slack",
    r"\+0\.64": "old slow hold slack",
    r"40\.78": "old slow Fmax estimate",
    r"92 max-slew": "old max-slew count",
    r"8 max-cap": "old max-cap count",
    r"2 max-fanout": "old max-fanout count",
    r"62 cycles/bit": "old I2C bit period",
    r"403,226": "old I2C bit rate",
    r"2,431": "old I2C certificate horizon",
    r"70-cycle": "old I2C byte boundary",
    r"74 passed": "old Python test count",
    r"33 / 33": "old RTL test count",
    r"33/33": "old RTL test count",
    r"4/4 jobs": "old GDS job count",
    r"four jobs": "old GDS job count",
    r"\bfrozen\b": "unsupported frozen claim",
    r"FROZEN": "unsupported frozen claim",
}
REQUIRED_SITE_FACTS = (
    "c0979b7",
    "52146817464",
    "52613004386",
    "21,049",
    "43.2%",
    "+11.36",
    "+0.66",
    "38.57",
    "78 passed",
    "39 / 39",
    "2,543",
    "64 cycles/bit",
    "72-cycle",
    "3/3 jobs",
    "docs/evidence/gds-c0979b7.md",
)
EVIDENCE_DOC = ROOT / "docs" / "evidence" / "gds-c0979b7.md"
OLD_EVIDENCE_DOC = ROOT / "docs" / "evidence" / "gds-8f7c894.md"
SHA256SUMS = ROOT / "docs" / "evidence" / "SHA256SUMS"
FONT_SIZE = re.compile(r"font-size:\s*([0-9.]+)px")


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

    # Guard against stale hardening claims, timing tables and test counts in shipped pages/scripts.
    text_files = sorted(
        path for path in SITE.rglob("*")
        if path.is_file() and path.suffix in {".html", ".js", ".css", ".svg"}
    )
    for path in text_files:
        rel = path.relative_to(SITE).as_posix()
        text = path.read_text(encoding="utf-8")
        for pattern, reason in STALE_SITE_PATTERNS.items():
            if re.search(pattern, text, re.I):
                errors.append(f"{rel}: stale fact ({reason}): /{pattern}/")

    index_text = (SITE / "index.html").read_text(encoding="utf-8")
    for fact in REQUIRED_SITE_FACTS:
        if fact not in index_text:
            errors.append(f"index.html: missing required current fact: {fact!r}")

    # Legibility floor: shipped CSS declarations must not drop below 11px.
    for path in text_files:
        if path.suffix not in {".css", ".html"}:
            continue
        rel = path.relative_to(SITE).as_posix()
        for match in FONT_SIZE.finditer(path.read_text(encoding="utf-8")):
            size = float(match.group(1))
            if size < MIN_FONT_PX:
                errors.append(f"{rel}: font-size {size:g}px is below the {MIN_FONT_PX:g}px floor")

    # Keep the static site lightweight enough for GitHub Pages and slow links.
    total_bytes = sum(path.stat().st_size for path in SITE.rglob("*") if path.is_file())
    if total_bytes > MAX_SITE_BYTES:
        errors.append(f"site/ is {total_bytes:,} bytes, over the {MAX_SITE_BYTES:,}-byte budget")

    # Evidence doc must exist for the current run and the superseded one must be gone.
    if not EVIDENCE_DOC.is_file():
        errors.append(f"missing evidence doc: {EVIDENCE_DOC.relative_to(ROOT)}")
    else:
        evidence_text = EVIDENCE_DOC.read_text(encoding="utf-8")
        for fact in ("c0979b7", "52146817464", "10/10", "21,049", "+11.363"):
            if fact not in evidence_text:
                errors.append(f"{EVIDENCE_DOC.relative_to(ROOT)}: missing {fact!r}")
    if OLD_EVIDENCE_DOC.exists():
        errors.append(f"superseded evidence doc still present: {OLD_EVIDENCE_DOC.relative_to(ROOT)}")
    if not SHA256SUMS.is_file():
        errors.append("missing docs/evidence/SHA256SUMS")
    else:
        lines = [line for line in SHA256SUMS.read_text(encoding="utf-8").splitlines() if line.strip()]
        if len(lines) != 10 or any(not re.match(r"^[0-9a-f]{64}  \S+$", line) for line in lines):
            errors.append("docs/evidence/SHA256SUMS: expected 10 '<sha256>  <path>' entries")

    if errors:
        print(f"site check failed ({len(errors)} error{'s' if len(errors) != 1 else ''}):")
        for error in errors:
            print(f"  - {error}")
        return 1

    print(f"site check passed: {len(pages)} HTML pages, {len(list(SITE.rglob('*.svg')))} SVGs, all local links and assets resolve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
