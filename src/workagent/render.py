"""Draw the annotated screenshot and write the capture files (PNG + JSON)."""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .elements import Display, Element

# Colour per element category (RGB). Vision-only boxes are drawn dashed.
CATEGORY_COLORS = {
    "input": (22, 163, 74),  # green   text fields, search, combo boxes
    "button": (37, 99, 235),  # blue    buttons, checkboxes, radios, tabs, pop-ups
    "link": (147, 51, 234),  # purple  links
    "menu": (13, 148, 136),  # teal    menus, menu-bar extras, Dock items
    "row": (217, 119, 6),  # amber   table / list / outline rows
    "other": (219, 39, 119),  # pink    sliders, steppers, clickable groups/images
    "vision": (234, 88, 12),  # orange  detector-only generic elements
}

_INPUT = ("text field", "text area", "search field", "password field", "combo box", "date field", "time field")
_BUTTONISH = ("button", "checkbox", "radio", "switch", "toggle", "tab", "pop-up", "segment", "disclosure", "sort")
_MENU = ("menu", "dock", "(dock)")


def category(e: Element) -> str:
    return category_of(e.kind, e.source)


def category_of(kind: str, source: str) -> str:
    k = kind.lower()
    if source == "vision" and k in ("element", "icon"):
        return "vision"
    if any(s in k for s in _INPUT):
        return "input"
    if k == "link" or k.startswith("link"):
        return "link"
    if any(s in k for s in _MENU):
        return "menu"
    if k == "row" or k.endswith(" row"):
        return "row"
    if any(s in k for s in _BUTTONISH):
        return "button"
    return "other"


def color_for(e: Element) -> tuple[int, int, int]:
    return CATEGORY_COLORS[category(e)]


def _font(size: int) -> ImageFont.ImageFont:
    for path in (
        "/System/Library/Fonts/SFNSMono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _dashed_rect(draw: ImageDraw.ImageDraw, box, color, width: int, dash: int) -> None:
    x1, y1, x2, y2 = box
    for (ax, ay, bx, by) in ((x1, y1, x2, y1), (x2, y1, x2, y2), (x2, y2, x1, y2), (x1, y2, x1, y1)):
        length = max(abs(bx - ax), abs(by - ay))
        if length <= 0:
            continue
        steps = int(length // (dash * 2)) + 1
        for i in range(steps):
            t0 = (i * 2 * dash) / length
            t1 = min(1.0, (i * 2 * dash + dash) / length)
            if t0 >= 1.0:
                break
            draw.line(
                (ax + (bx - ax) * t0, ay + (by - ay) * t0, ax + (bx - ax) * t1, ay + (by - ay) * t1),
                fill=color,
                width=width,
            )


def annotate(image: Image.Image, elements: list[Element], display: Display) -> Image.Image:
    s = display.scale
    base = image.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    lw = max(2, int(round(1.5 * s)))
    font = _font(max(10, int(round(9.5 * s))))

    for e in sorted(elements, key=lambda e: -e.area):  # big first so small boxes stay on top
        x1, y1 = display.to_image(e.x, e.y)
        x2, y2 = display.to_image(e.x + e.w, e.y + e.h)
        r, g, b = color_for(e)
        draw.rectangle((x1, y1, x2, y2), fill=(r, g, b, 28))
        if e.source == "vision":
            _dashed_rect(draw, (x1, y1, x2, y2), (r, g, b, 255), lw, int(4 * s))
        else:
            draw.rectangle((x1, y1, x2, y2), outline=(r, g, b, 255), width=lw)

    for e in elements:
        x1, y1 = display.to_image(e.x, e.y)
        r, g, b = color_for(e)
        tag = str(e.id)
        tb = draw.textbbox((0, 0), tag, font=font)
        tw, th = tb[2] - tb[0] + 2 * int(2 * s), tb[3] - tb[1] + 2 * int(1.5 * s)
        ty = y1 - th if y1 - th >= 0 else y1
        draw.rectangle((x1, ty, x1 + tw, ty + th), fill=(r, g, b, 235))
        draw.text((x1 + int(2 * s) - tb[0], ty + int(1.5 * s) - tb[1]), tag, font=font, fill=(255, 255, 255, 255))

    return Image.alpha_composite(base, overlay).convert("RGB")


_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(-\d+)?$")


def new_capture_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    d = root / stamp
    n = 1
    while d.exists():
        n += 1
        d = root / f"{stamp}-{n}"
    d.mkdir()
    return d


def prune_captures(root: Path, keep: int) -> None:
    if keep <= 0 or not root.is_dir():
        return
    dirs = sorted(p for p in root.iterdir() if p.is_dir() and _STAMP.match(p.name))
    for old in dirs[:-keep]:
        shutil.rmtree(old, ignore_errors=True)


def capture_doc(elements: list[Element], display: Display, meta: dict) -> dict:
    """The capture as written to elements.json (and shown in the viewer)."""
    els = []
    for e in elements:
        d = e.to_dict(display)
        d["category"] = category(e)
        els.append(d)
    return {
        **meta,
        "display": display.to_dict(),
        "coordinate_space": (
            "macOS global screen points: origin at the top-left of the main display, y grows downward. "
            "Click an element at its 'center'. 'image_bbox_px' is the box in screenshot.png pixels."
        ),
        "elements": els,
    }


def write_json(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False))


def write_thumbnail(image: Image.Image, path: Path, width: int = 480) -> None:
    h = max(1, round(image.height * width / image.width))
    image.convert("RGB").resize((width, h), Image.Resampling.LANCZOS).save(path, "JPEG", quality=80)


def front_app(doc: dict) -> str:
    """The app that was in front: the one whose menus fill the menu bar ("" if they weren't captured)."""
    return next((e.get("app") or "" for e in doc.get("elements", []) if e.get("kind") == "menu"), "")


def list_captures(root: Path, limit: int = 24) -> list[dict]:
    """Recent captures, newest first (for the viewer's home screen)."""
    if not root.is_dir():
        return []
    out = []
    for d in sorted((p for p in root.iterdir() if p.is_dir() and _STAMP.match(p.name)), reverse=True):
        meta = d / "elements.json"
        if not meta.exists():
            continue
        try:
            doc = json.loads(meta.read_text())
        except (OSError, ValueError):
            continue
        out.append(
            {
                "id": d.name,
                "captured_at": doc.get("captured_at", ""),
                "count": len(doc.get("elements", [])),
                "thumb": (d / "thumb.jpg").exists(),
                "app": front_app(doc),
            }
        )
        if len(out) >= limit:
            break
    return out
