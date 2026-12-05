"""Look at a page, then rebuild it — and check your rebuild against the original.

Two ideas, merged. craft-anything's loop is *inspect the target, build your own,
compare against the original, refine*; awesome-design-md's idea is that a design
system should be a plain markdown file an agent can read. Both are deterministic
work, so Samhati does them without a model and without a headless browser.

    samhati clone https://example.com --out site/     # capture, inline, write DESIGN.md
    samhati fidelity https://example.com --against site/   # score your rebuild

The fidelity check does not render pixels — that needs a browser. It compares what
can be compared exactly: title, heading structure, visible text, palette, fonts,
images, links, and form controls. It reports each signal separately so you can see
*what* differs, not just a number.

Scope: capture and comparison for study, migration and reimplementation. Reproducing
another site's design or content wholesale may breach its terms or copyright; that is
a decision for you and your lawyer, not a flag on this tool.
"""
from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

UA = "Mozilla/5.0 (compatible; samhati/0.3; +https://github.com/drsamonline/Samhati)"
MAX_HTML = 4 * 1024 * 1024
MAX_ASSET = 2 * 1024 * 1024
MAX_ASSETS = 60

HEX = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b")
RGB = re.compile(r"rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+")
FONT = re.compile(r"font-family\s*:\s*([^;}{]+)", re.I)
RADIUS = re.compile(r"border-radius\s*:\s*([^;}{]+)", re.I)
SHADOW = re.compile(r"box-shadow\s*:\s*([^;}{]+)", re.I)
SIZE = re.compile(r"font-size\s*:\s*([\d.]+)(px|rem|em)", re.I)
SPACING = re.compile(r"(?:margin|padding|gap)\s*:\s*([^;}{]+)", re.I)
CSS_VAR = re.compile(r"--([\w-]+)\s*:\s*([^;}{]+)")


# ---------------------------------------------------------------------------
class _Extract(HTMLParser):
    """One pass over the HTML: text, headings, links, images, scripts, styles, meta."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta: Dict[str, str] = {}
        self.headings: List[Tuple[str, str]] = []
        self.links: List[str] = []
        self.images: List[str] = []
        self.scripts: List[str] = []
        self.stylesheets: List[str] = []
        self.inline_css: List[str] = []
        self.inline_js: List[str] = []
        self.text_parts: List[str] = []
        self.controls = {"button": 0, "input": 0, "form": 0, "nav": 0, "a": 0}
        self._skip = 0
        self._heading: Optional[str] = None
        self._heading_text: List[str] = []
        self._in_style = False
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "noscript"):
            if tag == "script":
                self._in_script = True
            if tag == "style":
                self._in_style = True
            if tag == "noscript":
                self._skip += 1
        if tag == "script" and a.get("src"):
            self.scripts.append(a["src"])
        if tag == "link" and (a.get("rel") or "").lower() == "stylesheet" and a.get("href"):
            self.stylesheets.append(a["href"])
        if tag == "img" and a.get("src"):
            self.images.append(a["src"])
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
            self.controls["a"] += 1
        if tag in ("button", "input", "form", "nav"):
            self.controls[tag] += 1
        if tag == "meta":
            key = a.get("name") or a.get("property") or a.get("charset")
            if key and a.get("content"):
                self.meta[key.lower()] = a["content"]
        if tag in ("h1", "h2", "h3"):
            self._heading = tag
            self._heading_text = []

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False
        if tag == "style":
            self._in_style = False
        if tag == "noscript" and self._skip:
            self._skip -= 1
        if tag == self._heading:
            self.headings.append((self._heading, " ".join("".join(self._heading_text).split())))
            self._heading = None

    def handle_data(self, data):
        if self._in_style:
            self.inline_css.append(data)
            return
        if self._in_script:
            if data.strip():
                self.inline_js.append(data)
            return
        if self._skip:
            return
        if self._heading:
            self._heading_text.append(data)
        self.text_parts.append(data)

    @property
    def text(self) -> str:
        return " ".join(" ".join(self.text_parts).split())


# ---------------------------------------------------------------------------
def _host_is_private(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except ValueError:
        return True
    if host in ("localhost", ""):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False        # a hostname; DNS is not resolved here on purpose


def fetch(url: str, timeout: int = 20, allow_local: bool = False,
          max_bytes: int = MAX_HTML) -> Tuple[int, Dict[str, str], bytes]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs are fetched, not %r" % parsed.scheme)
    if not allow_local and _host_is_private(url):
        raise ValueError("refusing to fetch a private or loopback address: %s "
                         "(pass allow_local=True if you mean it)" % url)
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "text/html,text/css,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(max_bytes + 1)[:max_bytes]
            return resp.status, dict(resp.headers), body
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), b""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError("fetch failed for %s: %s" % (url, e))


ROBOTS_UA = "*"


def robots_allows(url: str, timeout: int = 10, allow_local: bool = False) -> Tuple[bool, str]:
    """Ask robots.txt before capturing. A missing or unreadable file means allowed.

    Minimal and conservative: only `User-agent: *` groups, `Disallow` and `Allow`
    prefix rules, longest match wins. It is not a full RFC 9309 implementation, and
    it says so rather than pretending otherwise.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return True, "non-http scheme"
    root = "%s://%s" % (parsed.scheme, parsed.netloc)
    try:
        status, _, body = fetch(root + "/robots.txt", timeout=timeout,
                                allow_local=allow_local, max_bytes=512 * 1024)
    except (RuntimeError, ValueError):
        return True, "robots.txt unavailable — treated as allowed"
    if status != 200 or not body:
        return True, "no robots.txt (HTTP %s) — treated as allowed" % status
    text = body.decode("utf-8", "replace")

    applies = False
    rules: List[Tuple[str, str]] = []
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            applies = value in ("*", ROBOTS_UA)
        elif applies and field in ("disallow", "allow"):
            rules.append((field, value))

    path = parsed.path or "/"
    best_len, decision = -1, True
    for field, value in rules:
        if value == "":
            continue
        if path.startswith(value) and len(value) >= best_len:
            best_len = len(value)
            decision = field == "allow"
    if decision:
        return True, "robots.txt allows %s" % path
    return False, "robots.txt disallows %s for User-agent: *" % path


class Capture:
    def __init__(self, url: str):
        self.url = url
        self.status = 0
        self.headers: Dict[str, str] = {}
        self.html = ""
        self.assets: Dict[str, bytes] = {}
        self.parsed = _Extract()
        self.errors: List[str] = []

    # -- derived facts ---------------------------------------------------
    @property
    def title(self) -> str:
        return self.parsed.title.strip()

    @property
    def text(self) -> str:
        return self.parsed.text

    def css(self) -> str:
        parts = list(self.parsed.inline_css)
        for href, body in self.assets.items():
            if href.endswith(".css") or b"{" in body[:400]:
                parts.append(body.decode("utf-8", "replace"))
        return "\n".join(parts)

    def summary(self) -> Dict[str, Any]:
        return {"url": self.url, "status": self.status, "title": self.title,
                "headings": len(self.parsed.headings), "links": len(self.parsed.links),
                "images": len(self.parsed.images), "scripts": len(self.parsed.scripts),
                "stylesheets": len(self.parsed.stylesheets), "assets": len(self.assets),
                "text_chars": len(self.text), "errors": self.errors}


def capture(url: str, inline: bool = True, allow_local: bool = False,
            timeout: int = 20, respect_robots: bool = True) -> Capture:
    cap = Capture(url)
    if respect_robots:
        ok, why = robots_allows(url, timeout=timeout, allow_local=allow_local)
        if not ok:
            raise PermissionError(why + " (pass --ignore-robots only if you have the right to)")
    status, headers, body = fetch(url, timeout=timeout, allow_local=allow_local)
    cap.status = status
    cap.headers = {k.lower(): v for k, v in headers.items()}
    cap.html = body.decode("utf-8", "replace")
    cap.parsed.feed(cap.html)
    # <title> is not exposed by HTMLParser's handle_data path reliably
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", cap.html)
    cap.parsed.title = html.unescape(m.group(1).strip()) if m else ""

    if not inline:
        return cap
    for ref in (cap.parsed.stylesheets + cap.parsed.scripts)[:MAX_ASSETS]:
        absolute = urllib.parse.urljoin(url, ref)
        if absolute in cap.assets:
            continue
        try:
            _, _, blob = fetch(absolute, timeout=timeout, allow_local=allow_local,
                               max_bytes=MAX_ASSET)
            cap.assets[absolute] = blob
        except (RuntimeError, ValueError) as e:
            cap.errors.append(str(e)[:160])
    return cap


# ---------------------------------------------------------------------------
def extract_tokens(css_text: str) -> Dict[str, Any]:
    """Design tokens from CSS: the palette, the type, the shape. Deterministic."""
    def top(values, limit=12):
        counts: Dict[str, int] = {}
        for v in values:
            key = " ".join(str(v).strip().split())
            if key:
                counts[key] = counts.get(key, 0) + 1
        return [k for k, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:limit]]

    colors = [c.lower() for c in HEX.findall(css_text)]
    colors += [" ".join(c.split()) for c in RGB.findall(css_text)]
    fonts = []
    for group in FONT.findall(css_text):
        for family in group.split(","):
            family = family.strip().strip("'\"").strip()
            if family and not family.startswith("var("):
                fonts.append(family)
    sizes = ["%s%s" % (n, u) for n, u in SIZE.findall(css_text)]
    radii = RADIUS.findall(css_text)
    shadows = SHADOW.findall(css_text)
    variables = {k: v.strip() for k, v in CSS_VAR.findall(css_text)}
    spacing = []
    for group in SPACING.findall(css_text):
        spacing += [v.strip() for v in group.split() if re.match(r"^[\d.]+(px|rem|em)$", v.strip())]

    return {
        "colors": top(colors, 16),
        "fonts": top(fonts, 8),
        "font_sizes": top(sizes, 10),
        "radii": top(radii, 8),
        "shadows": top(shadows, 6),
        "spacing": top(spacing, 10),
        "css_variables": dict(list(variables.items())[:40]),
        "counts": {"colors": len(set(colors)), "font_families": len(set(fonts))},
    }


def render_design_md(cap: Capture, tokens: Dict[str, Any]) -> str:
    """DESIGN.md: the design system as a file an agent reads before it writes CSS."""
    rows = ["# DESIGN.md", "",
            "Extracted from %s on first capture. Read this before writing any CSS; it is" % cap.url,
            "what the project already looks like, so a new component does not invent a palette.", ""]
    rows += ["## Page", "",
             "- title: %s" % (cap.title or "(none)"),
             "- headings: %d" % len(cap.parsed.headings),
             "- links: %d · images: %d · scripts: %d" % (
                 len(cap.parsed.links), len(cap.parsed.images), len(cap.parsed.scripts)),
             ""]
    if tokens["colors"]:
        rows += ["## Palette", ""]
        from . import colours as colour_mod
        # a name is easier to act on than a hex, and tokens-kit has 115 of them
        rows += ["- `%s`" % colour_mod.describe(c) for c in tokens["colors"]]
        rows.append("")
    if tokens["fonts"]:
        rows += ["## Type", ""]
        rows += ["- %s" % f for f in tokens["fonts"]]
        if tokens["font_sizes"]:
            rows += ["", "Sizes seen: " + ", ".join("`%s`" % s for s in tokens["font_sizes"])]
        rows.append("")
    if tokens["radii"] or tokens["shadows"]:
        rows += ["## Shape", ""]
        if tokens["radii"]:
            rows.append("- radii: " + ", ".join("`%s`" % r for r in tokens["radii"][:6]))
        if tokens["shadows"]:
            rows.append("- shadows: " + ", ".join("`%s`" % s for s in tokens["shadows"][:4]))
        rows.append("")
    if tokens["spacing"]:
        rows += ["## Spacing", "", "- " + ", ".join("`%s`" % s for s in tokens["spacing"]), ""]
    if tokens["css_variables"]:
        rows += ["## CSS variables already defined", ""]
        rows += ["- `--%s: %s`" % (k, v) for k, v in tokens["css_variables"].items()]
        rows.append("")
    if cap.parsed.headings:
        rows += ["## Structure", ""]
        rows += ["- `%s` %s" % (tag, text[:90]) for tag, text in cap.parsed.headings[:20]]
        rows.append("")
    rows += ["## Rules for this project", "",
             "- Reuse the palette above. Do not introduce a new colour without a reason.",
             "- Keep the type scale; do not add a size between two that already exist.",
             "- Reuse the radii and shadows rather than inventing near-duplicates.",
             "- Run `samhati fidelity <url> --against <dir>` after a change to see what drifted.",
             ""]
    return "\n".join(rows)


def write_site(cap: Capture, out_dir: Path, filename: str = "index.html") -> Dict[str, Any]:
    """Write a self-contained copy: CSS and JS inlined, image refs left as absolute URLs."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    doc = cap.html

    def inline_link(match: "re.Match") -> str:
        tag = match.group(0)
        href = match.group(1)
        absolute = urllib.parse.urljoin(cap.url, href)
        body = cap.assets.get(absolute)
        if body is None:
            return tag
        text = body.decode("utf-8", "replace")
        text = text.replace("</style", "<\\/style")
        return "<style>\n%s\n</style>" % text

    def inline_script(match: "re.Match") -> str:
        tag = match.group(0)
        src = match.group(1)
        absolute = urllib.parse.urljoin(cap.url, src)
        body = cap.assets.get(absolute)
        if body is None:
            return tag
        text = body.decode("utf-8", "replace")
        return "<script>\n%s\n</script>" % text.replace("</script", "<\\/script")

    doc = re.sub(r'(?is)<link[^>]+rel=["\']?stylesheet["\']?[^>]*href=["\']([^"\']+)["\'][^>]*>',
                 inline_link, doc)
    doc = re.sub(r'(?is)<link[^>]+href=["\']([^"\']+)["\'][^>]*rel=["\']?stylesheet["\']?[^>]*>',
                 inline_link, doc)
    doc = re.sub(r'(?is)<script[^>]+src=["\']([^"\']+)["\'][^>]*>\s*</script>', inline_script, doc)

    # make relative asset references absolute so the copy still resolves on disk
    def absolutise(tag: str, attr: str):
        pattern = re.compile(r'(?is)(<%s\b[^>]*?\b%s\s*=\s*)(["\'])([^"\']+)(\3)' % (tag, attr))

        def repl(m):
            value = m.group(4)
            if value.startswith(("data:", "#", "mailto:", "tel:", "javascript:")):
                return m.group(0)
            return "%s%s%s%s%s" % (m.group(1), m.group(2),
                                   urllib.parse.urljoin(cap.url, value), m.group(3), "")
        return pattern.sub(repl, doc)

    for tag, attr in (("img", "src"), ("source", "src"), ("video", "poster"),
                      ("link", "href"), ("a", "href")):
        doc = absolutise(tag, attr)

    index = out / filename
    index.write_text(doc, encoding="utf-8")
    tokens = extract_tokens(cap.css())
    design = out / "DESIGN.md"
    design.write_text(render_design_md(cap, tokens), encoding="utf-8")
    manifest = out / "capture.json"
    manifest.write_text(json.dumps({"summary": cap.summary(), "tokens": tokens,
                                    "assets": {k: len(v) for k, v in cap.assets.items()}},
                                   indent=2), encoding="utf-8")
    return {"index": index, "design": design, "manifest": manifest,
            "summary": cap.summary(), "tokens": tokens}


# ---------------------------------------------------------------------------
def _tokens_of(text: str) -> set:
    return {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z'\-]{2,}", text or "")}


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / max(1, len(a | b))


def fidelity(original: Capture, rebuilt_html: str, rebuilt_css: str = "") -> Dict[str, Any]:
    """Compare a rebuild to the original on signals that can be compared exactly."""
    local = _Extract()
    local.feed(rebuilt_html)
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", rebuilt_html)
    local.title = html.unescape(m.group(1).strip()) if m else ""

    orig_tokens = extract_tokens(original.css())
    local_css = rebuilt_css + "\n" + "\n".join(local.inline_css)
    local_tokens = extract_tokens(local_css)

    signals = []

    def add(name: str, weight: float, score: float, detail: str) -> None:
        signals.append({"signal": name, "weight": weight, "score": round(score, 3),
                        "detail": detail})

    add("title", 0.10, 1.0 if original.title == local.title else 0.0,
        "original %r vs rebuild %r" % (original.title[:60], local.title[:60]))

    oh = [(t, x.lower()) for t, x in original.parsed.headings]
    lh = [(t, x.lower()) for t, x in local.headings]
    add("headings", 0.15, _jaccard({x for _, x in oh}, {x for _, x in lh}),
        "%d vs %d headings; matched %d" % (len(oh), len(lh), len({x for _, x in oh} & {x for _, x in lh})))

    add("visible text", 0.30, _jaccard(_tokens_of(original.text), _tokens_of(local.text)),
        "%d vs %d distinct words" % (len(_tokens_of(original.text)), len(_tokens_of(local.text))))

    add("palette", 0.15, _jaccard(set(orig_tokens["colors"]), set(local_tokens["colors"])),
        "%d vs %d colours" % (len(orig_tokens["colors"]), len(local_tokens["colors"])))

    add("type", 0.10, _jaccard(set(orig_tokens["fonts"]), set(local_tokens["fonts"])),
        "%s vs %s" % (", ".join(orig_tokens["fonts"][:3]) or "none",
                      ", ".join(local_tokens["fonts"][:3]) or "none"))

    def ratio(a: int, b: int) -> float:
        if a == 0 and b == 0:
            return 1.0
        return min(a, b) / max(a, b)

    add("images", 0.05, ratio(len(original.parsed.images), len(local.images)),
        "%d vs %d" % (len(original.parsed.images), len(local.images)))
    add("links", 0.05, ratio(len(original.parsed.links), len(local.links)),
        "%d vs %d" % (len(original.parsed.links), len(local.links)))
    add("controls", 0.05, ratio(sum(original.parsed.controls.values()),
                                sum(local.controls.values())),
        "%s vs %s" % (original.parsed.controls, local.controls))
    add("structure", 0.05, ratio(len(original.parsed.scripts) + len(original.parsed.stylesheets),
                                 len(local.scripts) + len(local.stylesheets)),
        "scripts+stylesheets %d vs %d" % (
            len(original.parsed.scripts) + len(original.parsed.stylesheets),
            len(local.scripts) + len(local.stylesheets)))

    score = sum(s["weight"] * s["score"] for s in signals) / sum(s["weight"] for s in signals)
    worst = sorted(signals, key=lambda s: s["score"])[:3]
    return {"score": round(score * 100, 1),
            "signals": signals,
            "weakest": [w["signal"] for w in worst],
            "verdict": ("close" if score >= 0.85 else "recognisable" if score >= 0.6
                        else "different")}


def render_fidelity(result: Dict[str, Any], original: str, rebuilt: str) -> str:
    rows = ["# Fidelity — %.1f%% (%s)" % (result["score"], result["verdict"]), "",
            "- original: %s" % original,
            "- rebuild:  %s" % rebuilt,
            "",
            "| signal | weight | score | detail |", "|---|---|---|---|"]
    for s in result["signals"]:
        rows.append("| %s | %.2f | %.0f%% | %s |" % (s["signal"], s["weight"],
                                                     s["score"] * 100, s["detail"][:70]))
    rows += ["", "Weakest signals: %s" % ", ".join(result["weakest"]),
             "",
             "Compared without a browser: title, headings, text, palette, type, counts and",
             "structure. Pixels, layout and interaction are not measured — for those you need",
             "a renderer, and the honest answer is that this score is not a screenshot diff."]
    return "\n".join(rows)
