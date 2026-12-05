"""Pixel fidelity: render both, count the pixels that differ.

The structural score in `webclone.fidelity` compares text, palette and structure without a
browser. That answers "is this the same page" and cannot answer "does it look the same" —
layout, spacing, weights and overflow are invisible to it.

This renders both with headless Chromium and compares the images. Two optional pieces,
each detected and reported rather than assumed:

  a browser   chromium, google-chrome, chrome, or msedge
  Pillow      to decode the PNGs

Neither is a runtime dependency of Samhati. Without them the structural score still works,
and `samhati pixels` says exactly what is missing and how to install it.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

BROWSERS = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
            "chrome", "msedge", "microsoft-edge")
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 800
# A pixel within this distance of the original counts as a match: anti-aliasing and font
# hinting move single channels by a few units even when nothing has changed.
TOLERANCE = 16


def browser() -> Optional[str]:
    for name in BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return None


def pillow() -> bool:
    try:
        import PIL.Image  # noqa: F401
        return True
    except ImportError:
        return False


def available() -> Dict[str, Any]:
    found = browser()
    has_pillow = pillow()
    missing = []
    if not found:
        missing.append({"what": "a headless browser",
                        "fix": "install chromium, or: npx playwright install chromium"})
    if not has_pillow:
        missing.append({"what": "Pillow (to decode the screenshots)",
                        "fix": "pip install --user pillow"})
    return {"ok": bool(found and has_pillow), "browser": found, "pillow": has_pillow,
            "missing": missing}


def screenshot(target: str, out: Optional[Path] = None, width: int = DEFAULT_WIDTH,
               height: int = DEFAULT_HEIGHT, timeout: int = 60,
               allow_local: bool = True) -> Dict[str, Any]:
    """Render one page to a PNG. `target` is a URL or a local path."""
    info = available()
    if not info["ok"]:
        return {"ok": False, "error": "pixel comparison is unavailable",
                "missing": info["missing"]}
    url = target
    if not target.startswith(("http://", "https://", "file://")):
        path = Path(target).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.exists():
            return {"ok": False, "error": "no such file: %s" % target}
        url = path.resolve().as_uri()
    elif not allow_local and any(h in url for h in ("127.0.0.1", "localhost", "0.0.0.0")):
        return {"ok": False, "error": "refusing a local address (pass --allow-local)"}

    out = Path(out or (Path(tempfile.mkdtemp(prefix="samhati-shot-")) / "shot.png"))
    out.parent.mkdir(parents=True, exist_ok=True)
    command = [info["browser"], "--headless", "--disable-gpu", "--no-sandbox",
               "--hide-scrollbars", "--force-device-scale-factor=1",
               "--window-size=%d,%d" % (width, height),
               "--screenshot=%s" % out, url]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "the browser did not finish in %ds" % timeout}
    except OSError as e:
        return {"ok": False, "error": "cannot run %s: %s" % (info["browser"], e)}
    if not out.is_file():
        tail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()[-3:]
        return {"ok": False, "error": "the browser produced no image",
                "detail": " / ".join(tail)[:400]}
    return {"ok": True, "path": out, "url": url, "width": width, "height": height}


def compare(a: Path, b: Path, tolerance: int = TOLERANCE,
            diff_out: Optional[Path] = None) -> Dict[str, Any]:
    """How much of image `b` differs from image `a`, pixel by pixel."""
    if not pillow():
        return {"ok": False, "error": "Pillow is not installed",
                "fix": "pip install --user pillow"}
    try:
        # Optional by design: `pillow()` says it is importable, and this says it again at
        # the point of use, because a broken install passes the first check.
        from PIL import Image, ImageChops
    except ImportError:
        return {"ok": False, "error": "Pillow could not be imported",
                "fix": "pip install --user pillow"}
    try:
        left = Image.open(a).convert("RGB")
        right = Image.open(b).convert("RGB")
    except OSError as e:
        return {"ok": False, "error": "cannot read an image: %s" % e}

    original_sizes = (left.size, right.size)
    width = min(left.width, right.width)
    height = min(left.height, right.height)
    if (left.width, left.height) != (right.width, right.height):
        left = left.crop((0, 0, width, height))
        right = right.crop((0, 0, width, height))
    total = max(1, width * height)

    delta = ImageChops.difference(left, right)
    grey = delta.convert("L")
    histogram = grey.histogram()
    differing = sum(histogram[tolerance + 1:])
    match_pct = 100.0 * (total - differing) / total
    mean = sum(i * n for i, n in enumerate(histogram)) / total

    result = {"ok": True, "width": width, "height": height,
              "match_pct": round(match_pct, 2), "differing_pixels": differing,
              "mean_delta": round(mean, 2), "tolerance": tolerance,
              # measured before the crop: after it, the two are always the same size
              "identical_size": original_sizes[0] == original_sizes[1],
              "sizes": [list(original_sizes[0]), list(original_sizes[1])]}
    if diff_out:
        diff_out = Path(diff_out)
        diff_out.parent.mkdir(parents=True, exist_ok=True)
        delta.save(diff_out)
        result["diff_path"] = str(diff_out)
    return result


def compare_targets(original: str, rebuilt: str, width: int = DEFAULT_WIDTH,
                    height: int = DEFAULT_HEIGHT, tolerance: int = TOLERANCE,
                    diff_out: Optional[Path] = None, timeout: int = 60) -> Dict[str, Any]:
    """Screenshot both and compare. The one call a caller usually wants."""
    first = screenshot(original, width=width, height=height, timeout=timeout)
    if not first.get("ok"):
        return first
    second = screenshot(rebuilt, width=width, height=height, timeout=timeout)
    if not second.get("ok"):
        return second
    result = compare(first["path"], second["path"], tolerance=tolerance, diff_out=diff_out)
    result["original"] = str(first["path"])
    result["rebuilt"] = str(second["path"])
    return result


def render(result: Dict[str, Any]) -> str:
    if not result.get("ok"):
        rows = ["pixel comparison unavailable: %s" % (result.get("error") or "unknown")]
        for item in result.get("missing") or []:
            rows.append("  missing: %s" % item["what"])
            rows.append("  fix:     %s" % item["fix"])
        if result.get("detail"):
            rows.append("  detail: %s" % result["detail"])
        return "\n".join(rows)
    rows = ["%d×%d — %.2f%% of pixels match (tolerance %d/255)"
            % (result["width"], result["height"], result["match_pct"], result["tolerance"])]
    rows.append("  differing pixels: %d of %d   mean channel delta: %.2f"
                % (result["differing_pixels"], result["width"] * result["height"],
                   result["mean_delta"]))
    if not result.get("identical_size", True):
        rows.append("  the two renders were different sizes; compared over the overlap")
    if result.get("diff_path"):
        rows.append("  diff image: %s" % result["diff_path"])
    rows.append("  This measures pixels. A page can match to 99% and still be unusable "
                "to a screen reader.")
    return "\n".join(rows)


def to_json(result: Dict[str, Any]) -> str:
    import json
    return json.dumps({k: str(v) if isinstance(v, Path) else v
                       for k, v in result.items()}, indent=2)
