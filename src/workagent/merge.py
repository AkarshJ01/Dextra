"""Fuse accessibility elements, vision detections and OCR text into one element list."""

from __future__ import annotations

import re

import numpy as np

from .elements import Display, Element
from .vision import Detection, TextBox


def _arr(elems: list[Element]) -> np.ndarray:
    if not elems:
        return np.zeros((0, 4))
    return np.array([[e.x, e.y, e.x + e.w, e.y + e.h] for e in elems], dtype=float)


def _inter(box: np.ndarray, boxes: np.ndarray) -> np.ndarray:
    if len(boxes) == 0:
        return np.zeros(0)
    x1 = np.maximum(box[0], boxes[:, 0])
    y1 = np.maximum(box[1], boxes[:, 1])
    x2 = np.minimum(box[2], boxes[:, 2])
    y2 = np.minimum(box[3], boxes[:, 3])
    return np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)


def _areas(boxes: np.ndarray) -> np.ndarray:
    if len(boxes) == 0:
        return np.zeros(0)
    return (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])


def dedupe_ax(elems: list[Element]) -> list[Element]:
    """Drop near-identical AX boxes (e.g. a web link and its clickable child)."""
    if not elems:
        return []
    # Prefer real controls, then labelled ones, then smaller.
    order = sorted(elems, key=lambda e: (not e.strong, not e.label, e.area))
    boxes = _arr(order)
    areas = _areas(boxes)
    keep: list[int] = []
    kept_boxes = np.zeros((0, 4))
    kept_areas = np.zeros(0)
    for i, e in enumerate(order):
        if len(keep):
            inter = _inter(boxes[i], kept_boxes)
            union = areas[i] + kept_areas - inter
            same = inter / np.maximum(union, 1e-6) > 0.85
            # nested in a kept box of similar size: same control exposed twice (e.g. a host group and its button)
            small = inter / np.maximum(np.minimum(areas[i], kept_areas), 1e-6)
            ratio = np.minimum(areas[i], kept_areas) / np.maximum(np.maximum(areas[i], kept_areas), 1e-6)
            same |= (small >= 0.9) & (ratio >= 0.5)
            if np.any(same):
                kept = order[keep[int(np.argmax(same))]]
                if not kept.label and e.label:
                    kept.label = e.label  # keep the better label of the two
                continue
        keep.append(i)
        kept_boxes = np.vstack([kept_boxes, boxes[i]])
        kept_areas = np.append(kept_areas, areas[i])
    return [order[i] for i in keep]


def vision_to_elements(dets: list[Detection], display: Display) -> list[Element]:
    out = []
    for d in dets:
        x1, y1 = display.to_screen(d.box[0], d.box[1])
        x2, y2 = display.to_screen(d.box[2], d.box[3])
        out.append(
            Element(
                x=x1,
                y=y1,
                w=x2 - x1,
                h=y2 - y1,
                source="vision",
                kind=d.kind,
                role=d.model,
                score=d.score,
                strong=False,
            )
        )
    return out


# AX controls that are clicked as a whole: a vision box inside one is just a part of it (its icon or text).
_WHOLE_KINDS = ("row", "button", "segment", "tab", "menu", "link", "checkbox", "radio", "switch", "dock", "pop-up",
                "menu item", "sort button", "toggle", "menu bar extra")


def filter_vision(vision: list[Element], ax: list[Element], passive: list[Element], display_area: float = 0.0) -> list[Element]:
    """Remove vision boxes that duplicate an AX element, group several AX elements, or sit on plain text."""
    ax_boxes = _arr(ax)
    ax_areas = _areas(ax_boxes)
    whole = np.array(
        [any(k in e.kind.lower() for k in _WHOLE_KINDS) and (not display_area or e.area < 0.05 * display_area) for e in ax],
        dtype=bool,
    )
    text_boxes = _arr([p for p in passive if p.kind == "text"])
    kept = []
    for v in vision:
        vb = np.array([v.x, v.y, v.x + v.w, v.y + v.h])
        va = max(v.area, 1e-6)
        if len(ax_boxes):
            inter = _inter(vb, ax_boxes)
            union = va + ax_areas - inter
            iou = inter / np.maximum(union, 1e-6)
            if np.any(iou >= 0.4):
                continue
            small = inter / np.maximum(np.minimum(va, ax_areas), 1e-6)
            ratio = va / np.maximum(ax_areas, 1e-6)
            if np.any((small >= 0.8) & (ratio >= 0.3) & (ratio <= 3.0)):
                continue  # same control, slightly different box
            inside = inter / np.maximum(ax_areas, 1e-6)  # how much of each AX element lies in the vision box
            if np.count_nonzero(inside >= 0.9) >= 2:
                continue  # a box around a group of real controls
            if np.any(whole & (inter / va >= 0.85)):
                continue  # the icon or text of a row / button that is already one clickable element
            touches_ax = np.any(inter / va > 0.2)
        else:
            touches_ax = False
        if len(text_boxes) and not touches_ax:
            covered = float(np.sum(_inter(vb, text_boxes))) / va
            if covered >= 0.6:
                continue  # plain (non-clickable) text that the detector mistook for a control
        kept.append(v)
    return kept


def attach_text_labels(elems: list[Element], texts: list[TextBox], display: Display) -> None:
    """Give unlabelled elements the OCR text that lies inside them."""
    if not texts:
        return
    centers = []
    for t in texts:
        cx, cy = display.to_screen((t.box[0] + t.box[2]) / 2, (t.box[1] + t.box[3]) / 2)
        centers.append((cx, cy, t.text))
    for e in elems:
        if e.label:
            continue
        if e.source == "ax" and any(k in e.kind for k in ("text field", "text area", "password", "combo box", "pop-up")):
            continue  # text inside an input / pop-up is its content or current value, not its name
        inside = [(cy, cx, s) for cx, cy, s in centers if e.x - 2 <= cx <= e.x + e.w + 2 and e.y - 2 <= cy <= e.y + e.h + 2]
        if inside:
            inside.sort(key=lambda t: (round(t[0] / 8), t[1]))
            words = [s for _, _, s in inside]
            if len(words) > 1 and words[0] in ("Q", "q", "O", "o", "@"):
                words = words[1:]  # a magnifying-glass / icon glyph read as a letter
            e.label = strip_icon_glyph(" ".join(words))[:100]


_GLYPH_PREFIX = re.compile(r"^(?:[QqOo@©®]|\d{1,2}|[^\w\s(\[“\"'#$€£+-])\s+(?=[A-Z][a-z])")


def strip_icon_glyph(label: str) -> str:
    """OCR often reads the icon in front of a caption as a letter or number: '9 Connect' → 'Connect'."""
    out = _GLYPH_PREFIX.sub("", label.strip(), count=1)
    return out if len(out) >= 2 else label.strip()


# Controls that are usually named by text placed next to them rather than by their own title
_NEEDS_NEAR = ("switch", "toggle", "checkbox", "slider", "text field", "text area", "pop-up", "combo box", "stepper",
               "radio", "color well", "date field", "time field", "search field", "password field")


def _lines(texts: list[TextBox], display: Display) -> list[tuple[float, float, float, float, str]]:
    """OCR words in screen points: (x1, y1, x2, y2, text)."""
    out = []
    for t in texts:
        x1, y1 = display.to_screen(t.box[0], t.box[1])
        x2, y2 = display.to_screen(t.box[2], t.box[3])
        out.append((x1, y1, x2, y2, t.text))
    return out


def _phrase_left_of(words, e: Element, max_gap: float, blockers: list[Element]) -> str:
    cy = e.cy
    same = [w for w in words if w[1] - 3 <= cy <= w[3] + 3 and w[2] <= e.x + 2]
    if not same:
        return ""
    same.sort(key=lambda w: -w[2])
    first = same[0]
    if e.x - first[2] > max_gap:
        return ""
    gx1, gx2 = first[2], e.x
    for b in blockers:  # another control between the text and this one: the text is not ours
        if b is e or (b.x <= e.x and b.x + b.w >= e.x + e.w):
            continue
        if b.y <= cy <= b.y + b.h and b.x >= gx1 - 1 and b.x + b.w <= gx2 + 1 and b.w > 4:
            return ""
    phrase, left = [first[4]], first[0]
    for w in same[1:]:
        if left - w[2] <= 10:
            phrase.insert(0, w[4])
            left = w[0]
    return " ".join(phrase).strip().rstrip(":").strip()


def _phrase_above(words, e: Element) -> str:
    cands = [w for w in words if 0 <= e.y - w[3] <= 22 and w[0] >= e.x - 8 and w[0] <= e.x + e.w * 0.6]
    if not cands:
        return ""
    cands.sort(key=lambda w: (round(w[1] / 6), w[0]))
    y0 = cands[0][1]
    return " ".join(w[4] for w in cands if abs(w[1] - y0) < 6).strip().rstrip(":").strip()


def _phrase_right_of(words, e: Element) -> str:
    cy = e.cy
    same = sorted((w for w in words if w[1] - 3 <= cy <= w[3] + 3 and w[0] >= e.x + e.w - 2), key=lambda w: w[0])
    if not same or same[0][0] - (e.x + e.w) > 12:
        return ""
    phrase, right = [same[0][4]], same[0][2]
    for w in same[1:]:
        if w[0] - right <= 10:
            phrase.append(w[4])
            right = w[2]
        else:
            break
    return " ".join(phrase)


def attach_near_labels(elems: list[Element], texts: list[TextBox], display: Display) -> None:
    """Name unlabelled controls after the text beside them (\"Volume: [slider]\", \"Wi-Fi ....... [switch]\")."""
    if not texts:
        return
    words = _lines(texts, display)
    for e in elems:
        if e.label or e.near_label:
            continue
        k = e.kind.lower()
        if any(n in k for n in _NEEDS_NEAR):
            e.near_label = (_phrase_left_of(words, e, 450, elems) or _phrase_above(words, e))[:80]
        elif e.source == "vision" and e.w <= 48 and e.h <= 48:
            e.near_label = strip_icon_glyph(_phrase_right_of(words, e))[:80]  # an icon followed by its caption


# Windows that are not apps the user works in (they never own a detected control)
_SKIP_OWNERS = ("Window Server", "Screenshot", "WorkAgent", "Python", "python3")


def assign_windows(vision: list[Element], ax: list[Element], windows) -> None:
    """Tell each image-only element which app (and window) it sits in: the front-most window under its centre.

    The app matters for what an icon means – a ▶ in a code editor runs the program, in a music app it plays.
    """
    wins = [w for w in windows or () if w.alpha > 0.05 and w.w >= 20 and w.h >= 12 and w.owner not in _SKIP_OWNERS]
    if not wins:
        return
    titles: dict[int, str] = {}
    for w in wins:
        counts: dict[str, int] = {}
        for a in ax:
            if a.pid == w.pid and a.window_title and w.x <= a.cx <= w.x + w.w and w.y <= a.cy <= w.y + w.h:
                counts[a.window_title] = counts.get(a.window_title, 0) + 1
        if counts:
            titles[w.number] = max(counts, key=counts.get)
    for e in vision:
        for w in wins:  # front-most first
            if w.x <= e.cx <= w.x + w.w and w.y <= e.cy <= w.y + w.h:
                if not e.app:
                    e.app, e.pid = w.owner, w.pid
                    e.window_title = e.window_title or titles.get(w.number, "")
                break


def merge(
    display: Display,
    ax_elements: list[Element],
    ax_passive: list[Element],
    detections: list[Detection],
    texts: list[TextBox],
    windows=None,
) -> list[Element]:
    disp_box = display.box
    ax = [
        e
        for e in dedupe_ax(ax_elements)
        if e.cx >= disp_box[0] and e.cx <= disp_box[2] and e.cy >= disp_box[1] and e.cy <= disp_box[3]
    ]
    vision = filter_vision(vision_to_elements(detections, display), ax, ax_passive, display.w * display.h)
    assign_windows(vision, ax, windows)
    elems = ax + vision
    attach_text_labels(elems, texts, display)
    attach_near_labels(elems, texts, display)
    # Reading order: top-to-bottom in ~14pt bands of centre-y, then left-to-right.
    elems.sort(key=lambda e: (round(e.cy / 14), e.x))
    for i, e in enumerate(elems, 1):
        e.id = i
    return elems
