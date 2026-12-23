"""Shared data types: UI elements, displays, and box geometry helpers.

Coordinate conventions used everywhere in this package:

* **Screen points** — macOS global display coordinates, origin at the top-left
  corner of the main display, y grows downward.  This is what CGEvent,
  pyautogui, cliclick, AppleScript etc. use, so element centres in this space
  can be clicked directly.
* **Image pixels** — pixel coordinates in the captured screenshot.  On a Retina
  display one point is two pixels (``Display.scale``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

Box = tuple[float, float, float, float]  # x1, y1, x2, y2


@dataclass
class Display:
    """A physical display, in global screen points."""

    display_id: int
    x: float
    y: float
    w: float
    h: float
    scale: float = 2.0  # image pixels per screen point
    name: str = ""

    @property
    def box(self) -> Box:
        return (self.x, self.y, self.x + self.w, self.y + self.h)

    def to_image(self, sx: float, sy: float) -> tuple[float, float]:
        return ((sx - self.x) * self.scale, (sy - self.y) * self.scale)

    def to_screen(self, px: float, py: float) -> tuple[float, float]:
        return (self.x + px / self.scale, self.y + py / self.scale)

    def to_dict(self) -> dict:
        return {
            "id": self.display_id,
            "name": self.name,
            "x": self.x,
            "y": self.y,
            "width": self.w,
            "height": self.h,
            "scale": self.scale,
        }


@dataclass
class Element:
    """One interactable thing on screen. Geometry is in global screen points."""

    x: float
    y: float
    w: float
    h: float
    source: str  # "ax" (accessibility tree) or "vision" (detector)
    kind: str  # friendly type, e.g. "button", "text field", "link"
    label: str = ""
    role: str = ""  # raw AX role / detector class
    app: str = ""
    pid: int = 0
    score: float = 1.0
    id: int = 0
    # What the app itself tells us about the element (accessibility metadata)
    help: str = ""  # tooltip text
    value: str = ""  # current state / value, e.g. "on", "selected", "50", "Medium"
    url: str = ""  # link target
    identifier: str = ""  # developer identifier (AXIdentifier / DOM id / class list)
    shortcut: str = ""  # keyboard shortcut of a menu item, e.g. "⇧⌘N"
    menu_items: list[str] = field(default_factory=list)  # items of the menu this element opens
    ax_actions: list[str] = field(default_factory=list)  # e.g. AXPress, AXShowMenu, AXIncrement
    expanded: bool | None = None
    running: bool | None = None  # Dock items: is the app running
    window_title: str = ""
    section: str = ""  # nearest labelled container (group, toolbar, list, web page title, ...)
    container: str = ""  # toolbar | sidebar | dialog | table | list | web page | menu | tabs | menu bar | Dock
    bundle: str = ""
    near_label: str = ""  # text next to an unlabelled control (e.g. the row text left of a switch)
    # Image classification
    icon: str = ""  # icon class from the classifier, e.g. "settings", "share"
    icon_score: float = 0.0
    # Function inference ("what happens if you click this")
    action: str = ""
    action_source: str = ""  # tooltip | accessibility | label | icon | context | claude | fallback
    confidence: float = 0.0
    effect: str = ""  # navigate | open | toggle | input | create | destructive | dismiss | menu | media | select | info
    notes: list[str] = field(default_factory=list)
    # Internal bookkeeping (not exported)
    window_number: int | None = field(default=None, repr=False)
    context: str = field(default="window", repr=False)  # window | menubar | dock
    strong: bool = field(default=True, repr=False)  # role is a real control (vs. "has AXPress")
    in_web: bool = field(default=False, repr=False)  # part of a web page (not of the browser around it)
    order: int = field(default=0, repr=False)  # position in the app's own reading order
    facts: list[str] = field(default_factory=list, repr=False, compare=False)  # what is written with an item of a list
    also: list[str] = field(default_factory=list, repr=False, compare=False)  # names of other links to the same place
    ref: object = field(default=None, repr=False, compare=False)  # the live AXUIElement, to act on it directly

    @property
    def box(self) -> Box:
        return (self.x, self.y, self.x + self.w, self.y + self.h)

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    def contains(self, sx: float, sy: float) -> bool:
        return self.x <= sx <= self.x + self.w and self.y <= sy <= self.y + self.h

    @property
    def name(self) -> str:
        """Best human-readable name for the element."""
        if self.label or self.near_label:
            return self.label or self.near_label
        if not self.icon:
            return ""
        words = self.icon.replace("_", " ")
        if words.endswith("icon"):  # app icon / file icon
            return words.capitalize()
        return f"{words.capitalize()} button" if words != "dot" else "Colour dot"

    def describe(self) -> str:
        label = f" “{self.name}”" if self.name else ""
        return f"{self.kind}{label}"

    def to_dict(self, display: Display | None = None) -> dict:
        d = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "source": self.source,
            "role": self.role,
            "app": self.app,
            "score": round(self.score, 3),
            "action": self.action,
            "action_source": self.action_source,
            "confidence": round(self.confidence, 2),
            "effect": self.effect,
            "center": {"x": round(self.cx, 1), "y": round(self.cy, 1)},
            "bbox": {
                "x": round(self.x, 1),
                "y": round(self.y, 1),
                "width": round(self.w, 1),
                "height": round(self.h, 1),
            },
        }
        optional = {
            "name": self.name,
            "help": self.help,
            "value": self.value,
            "url": self.url,
            "identifier": self.identifier,
            "shortcut": self.shortcut,
            "menu_items": self.menu_items,
            "window_title": self.window_title,
            "section": self.section,
            "container": self.container,
            "near_label": self.near_label,
            "icon": self.icon,
            "icon_score": round(self.icon_score, 3) if self.icon else 0,
            "notes": self.notes,
        }
        d.update({k: v for k, v in optional.items() if v})
        if self.expanded is not None:
            d["expanded"] = self.expanded
        if self.running is not None:
            d["running"] = self.running
        if display is not None:
            px1, py1 = display.to_image(self.x, self.y)
            d["image_bbox_px"] = {
                "x": round(px1),
                "y": round(py1),
                "width": round(self.w * display.scale),
                "height": round(self.h * display.scale),
            }
        return d


# --------------------------------------------------------------------------- geometry


def area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def intersection(a: Box, b: Box) -> Box | None:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def inter_area(a: Box, b: Box) -> float:
    i = intersection(a, b)
    return area(i) if i else 0.0


def iou(a: Box, b: Box) -> float:
    i = inter_area(a, b)
    if i <= 0:
        return 0.0
    return i / (area(a) + area(b) - i)


def overlap_small(a: Box, b: Box) -> float:
    """Intersection divided by the area of the smaller box (1.0 = one contains the other)."""
    i = inter_area(a, b)
    if i <= 0:
        return 0.0
    return i / max(1e-6, min(area(a), area(b)))


def covered_fraction(a: Box, b: Box) -> float:
    """Fraction of box ``a`` that lies inside box ``b``."""
    i = inter_area(a, b)
    return i / max(1e-6, area(a))


def union_box(boxes: Iterable[Box]) -> Box | None:
    boxes = list(boxes)
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )
