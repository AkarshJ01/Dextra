"""Generate the WorkAgent agent cursor: app icon, cursor PNGs, action-state sheets, animated demo.

The cursor is drawn as SVG and rasterised with headless Google Chrome.
Run:  .venv/bin/python assets/cursor/make_cursor.py
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
OUT = Path(__file__).resolve().parent

# ----------------------------------------------------------------------------- palette
LEAF_HI = "#DCFFDC"
LEAF = "#90EE90"         # the cursor: light green
LEAF_DEEP = "#46C86A"
HALO = "#6FE48A"
RING = "#2FAE5C"         # rings, ripples, trails: dark enough for white pages
OUTLINE = "#0F5A2E"
UI_BLUE = "#3B7BFF"      # the mock apps the cursor is shown over, not the cursor
GREEN = "#15803D"        # done: much deeper than the cursor
AMBER = "#F59E0B"
FONT = "-apple-system, 'SF Pro Text', 'Helvetica Neue', system-ui, sans-serif"

# ----------------------------------------------------------------------------- geometry
# Base shape: tip at the origin, symmetric about +x. A soft arrowhead with a shallow notch.
HALF = math.radians(27)   # half of the tip angle
LW = 100.0                # tip -> wing length
LN = 76.0                 # tip -> notch (shallow notch keeps it smooth, still reads as a pointer)
RADII = [7.0, 19.0, 22.0, 19.0]  # tip, upper wing, notch, lower wing
AXIS = math.radians(58)  # rotate so the left edge is ~5 deg off vertical, like a classic pointer
K = 0.6                   # corner smoothness (cubic handle length)


def _norm(v):
    n = math.hypot(*v)
    return (v[0] / n, v[1] / n)


def _base_verts():
    return [
        (0.0, 0.0),
        (LW * math.cos(HALF), -LW * math.sin(HALF)),
        (LN, 0.0),
        (LW * math.cos(HALF), LW * math.sin(HALF)),
    ]


def _corners(verts):
    """For each vertex return (A, C1, C2, B): a cubic that rounds the corner."""
    n = len(verts)
    out = []
    for i, p in enumerate(verts):
        q, s = verts[i - 1], verts[(i + 1) % n]
        u, w = _norm((q[0] - p[0], q[1] - p[1])), _norm((s[0] - p[0], s[1] - p[1]))
        theta = math.acos(max(-1.0, min(1.0, u[0] * w[0] + u[1] * w[1])))
        d = RADII[i] / math.tan(theta / 2)
        d = min(d, 0.45 * math.dist(p, q), 0.45 * math.dist(p, s))
        a = (p[0] + u[0] * d, p[1] + u[1] * d)
        b = (p[0] + w[0] * d, p[1] + w[1] * d)
        c1 = (a[0] + (p[0] - a[0]) * K, a[1] + (p[1] - a[1]) * K)
        c2 = (b[0] + (p[0] - b[0]) * K, b[1] + (p[1] - b[1]) * K)
        out.append((a, c1, c2, b))
    return out


_CORNERS = _corners(_base_verts())
_a, _c1, _c2, _b = _CORNERS[0]
# The visible apex of the rounded tip: this is the hotspot.
APEX = ((_a[0] + 3 * _c1[0] + 3 * _c2[0] + _b[0]) / 8, (_a[1] + 3 * _c1[1] + 3 * _c2[1] + _b[1]) / 8)


# The ball the cursor forges into while the agent is thinking: same area as the cursor, centred on
# its centre of mass, drawn with the same 4-corner path structure so every point can morph 1:1.
BALL_O = (55.0, 0.0)   # area centroid of the arrowhead in base coords
BALL_R = 33.0          # sqrt(area / pi): the ball keeps the cursor's "mass"
_KAPPA = 0.5523        # cubic handle length for a quarter circle


def _ball_corners(wob=0.0):
    """Circle (or slightly squashed ellipse when wob>0) as 4 quarter arcs: tip->left, wings->top/bottom, notch->right."""
    ox, oy = BALL_O
    pt = lambda a: (ox + BALL_R * math.cos(a) * (1 + wob), oy + BALL_R * math.sin(a) * (1 - wob))
    tg = lambda a: (-BALL_R * math.sin(a) * (1 + wob), BALL_R * math.cos(a) * (1 - wob))
    out = []
    for deg in (180, 270, 360, 450):
        a0, a1 = math.radians(deg - 45), math.radians(deg + 45)
        A, B, t0, t1 = pt(a0), pt(a1), tg(a0), tg(a1)
        out.append((A, (A[0] + _KAPPA * t0[0], A[1] + _KAPPA * t0[1]), (B[0] - _KAPPA * t1[0], B[1] - _KAPPA * t1[1]), B))
    return out


def shape_corners(morph=0.0, spin=0.0, wob=0.0, pulse=1.0):
    """Cursor corners morphed toward the ball by `morph`, scaled by `pulse` and turned by `spin` about the centroid."""
    if morph <= 0 and spin == 0 and pulse == 1:
        return _CORNERS
    ox, oy = BALL_O
    c, sn = math.cos(spin), math.sin(spin)
    out = []
    for cc, bc in zip(_CORNERS, _ball_corners(wob)):
        pts = []
        for p, q in zip(cc, bc):
            x = ox + (p[0] + (q[0] - p[0]) * morph - ox) * pulse
            y = oy + (p[1] + (q[1] - p[1]) * morph - oy) * pulse
            dx, dy = x - ox, y - oy
            pts.append((ox + dx * c - dy * sn, oy + dx * sn + dy * c))
        out.append(tuple(pts))
    return out


def _xf(pt, tip, s, rot=AXIS):
    """Base coords -> screen coords: hotspot lands on `tip`, scaled by s, rotated by `rot` about the tip."""
    x, y = pt[0] - APEX[0], pt[1] - APEX[1]
    c, sn = math.cos(rot), math.sin(rot)
    return (tip[0] + s * (x * c - y * sn), tip[1] + s * (x * sn + y * c))


def cursor_d(tip, s, rot=AXIS, corners=None) -> str:
    cs = [[_xf(p, tip, s, rot) for p in corner] for corner in (corners or _CORNERS)]
    f = lambda p: f"{p[0]:.2f},{p[1]:.2f}"
    parts = [f"M{f(cs[0][3])}"]
    for i in range(1, len(cs) + 1):
        a, c1, c2, b = cs[i % len(cs)]
        parts.append(f"L{f(a)} C{f(c1)} {f(c2)} {f(b)}")
    return " ".join(parts) + " Z"


def cursor_bbox(tip, s, rot=AXIS, corners=None):
    pts = [_xf(p, tip, s, rot) for corner in (corners or _CORNERS) for p in corner]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def local(tip, s, x, y, rot=AXIS):
    """Point given in the resting cursor's frame (tip-relative) -> screen, following the body's swing."""
    d = rot - AXIS
    c, sn = math.cos(d), math.sin(d)
    return (tip[0] + s * (x * c - y * sn), tip[1] + s * (x * sn + y * c))


# ----------------------------------------------------------------------------- documents
class Doc:
    """Collects shared <defs> (blur filters keyed by sigma) for one HTML document."""

    def __init__(self):
        self.blurs: set[float] = set()
        self.extra: list[str] = []
        self._n = 0

    def uid(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n}"

    def blur(self, sigma: float) -> str:
        sigma = round(max(0.3, sigma), 1)
        self.blurs.add(sigma)
        return f"url(#b{str(sigma).replace('.', '_')})"

    def defs(self) -> str:
        filters = "".join(
            f'<filter id="b{str(sg).replace(".", "_")}" x="-150%" y="-150%" width="400%" height="400%" '
            f'color-interpolation-filters="sRGB"><feGaussianBlur stdDeviation="{sg}"/></filter>'
            for sg in sorted(self.blurs)
        )
        return f"""<svg width="0" height="0" style="position:absolute"><defs>
<linearGradient id="body" x1="0.15" y1="0" x2="0.85" y2="1">
  <stop offset="0" stop-color="{LEAF_HI}"/><stop offset="0.42" stop-color="{LEAF}"/><stop offset="1" stop-color="{LEAF_DEEP}"/>
</linearGradient>
<linearGradient id="sheen" x1="0" y1="0" x2="0" y2="1">
  <stop offset="0" stop-color="#fff" stop-opacity="0.55"/><stop offset="0.45" stop-color="#fff" stop-opacity="0"/>
</linearGradient>
<radialGradient id="aura"><stop offset="0" stop-color="{HALO}" stop-opacity="0.45"/>
  <stop offset="0.55" stop-color="{HALO}" stop-opacity="0.12"/><stop offset="1" stop-color="{HALO}" stop-opacity="0"/></radialGradient>
<radialGradient id="auraGreen"><stop offset="0" stop-color="{GREEN}" stop-opacity="0.35"/>
  <stop offset="1" stop-color="{GREEN}" stop-opacity="0"/></radialGradient>
<linearGradient id="green" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#22A855"/><stop offset="1" stop-color="#15803D"/></linearGradient>
<linearGradient id="amber" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FCD34D"/><stop offset="1" stop-color="#F59E0B"/></linearGradient>
{filters}{"".join(self.extra)}</defs></svg>"""


def cursor_svg(doc: Doc, tip, s, *, glow=1.0, press=1.0, opacity=1.0, halo=True, rim=True, rot=AXIS,
               morph=0.0, spin=0.0, wob=0.0, pulse=1.0) -> str:
    """The cursor with its glowing halo. press<1 squashes toward the hotspot (a click); rot swings it about the tip.
    morph 0..1 forges it into a ball of the same area; spin turns that ball about its centre."""
    s2 = s * press
    corners = shape_corners(morph, spin, wob, pulse)
    d = cursor_d(tip, s2, rot, corners)
    x0, y0, x1, y1 = cursor_bbox(tip, s2, rot, corners)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    g = []
    if halo:
        r = 1.25 * max(x1 - x0, y1 - y0)
        g.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="url(#aura)" opacity="{min(1, 0.9 * glow):.3f}"/>')
        # three stacked glows: wide bloom, halo, tight inner glow
        g.append(f'<path d="{d}" fill="{LEAF}" stroke="{LEAF}" stroke-width="{26 * s2:.2f}" stroke-linejoin="round" '
                 f'opacity="{min(1, 0.30 * glow):.3f}" filter="{doc.blur(20 * s2)}"/>')
        g.append(f'<path d="{d}" fill="{HALO}" stroke="{HALO}" stroke-width="{12 * s2:.2f}" stroke-linejoin="round" '
                 f'opacity="{min(1, 0.55 * glow):.3f}" filter="{doc.blur(8 * s2)}"/>')
        g.append(f'<path d="{d}" fill="{LEAF_HI}" stroke="{LEAF_HI}" stroke-width="{4 * s2:.2f}" stroke-linejoin="round" '
                 f'opacity="{min(1, 0.85 * glow):.3f}" filter="{doc.blur(2.6 * s2)}"/>')
    if rim:
        g.append(f'<path d="{d}" fill="none" stroke="{OUTLINE}" stroke-opacity="0.6" stroke-width="{4.4 * s2 + 2 * min(1, s2 / 0.4):.2f}" stroke-linejoin="round"/>')
        g.append(f'<path d="{d}" fill="none" stroke="#FFFFFF" stroke-opacity="0.95" stroke-width="{4.4 * s2:.2f}" stroke-linejoin="round"/>')
    g.append(f'<path d="{d}" fill="url(#body)"/>')
    g.append(f'<path d="{d}" fill="url(#sheen)" opacity="{1 - 0.6 * morph:.3f}"/>')
    if morph > 0.01:
        g.append(ball_surface(doc, d, tip, s2, rot, spin, pulse, morph))
    g.append(f'<path d="{d}" fill="none" stroke="#0B5A2C" stroke-opacity="0.25" stroke-width="{0.9 * s2:.2f}"/>')
    return f'<g opacity="{opacity:.3f}">{"".join(g)}</g>'


def ball_surface(doc: Doc, d, tip, s, rot, spin, pulse, morph) -> str:
    """What makes the ball read as spinning: shading that turns with it, a glowing core swirling inside,
    and a glassy highlight that stays put because the light does not move."""
    bx, by = _xf(BALL_O, tip, s, rot)
    R = BALL_R * s * pulse
    ang = spin + rot - AXIS
    deg = math.degrees(ang)
    gid, cid = doc.uid("sw"), doc.uid("cl")
    doc.extra.append(
        f'<linearGradient id="{gid}" gradientUnits="userSpaceOnUse" x1="{bx - R:.2f}" y1="{by:.2f}" x2="{bx + R:.2f}" y2="{by:.2f}" '
        f'gradientTransform="rotate({deg:.2f} {bx:.2f} {by:.2f})">'
        f'<stop offset="0" stop-color="#FFFFFF" stop-opacity="0.55"/><stop offset="0.4" stop-color="#FFFFFF" stop-opacity="0"/>'
        f'<stop offset="0.6" stop-color="#0B5A2C" stop-opacity="0"/><stop offset="1" stop-color="#0B5A2C" stop-opacity="0.5"/></linearGradient>'
        f'<clipPath id="{cid}"><path d="{d}"/></clipPath>')
    layers = [f'<path d="{d}" fill="url(#{gid})"/>']
    for lag, a in ((0.0, 0.9), (0.45, 0.5), (0.9, 0.25)):
        ca = ang - lag
        ex, ey = bx + 0.44 * R * math.cos(ca), by + 0.44 * R * math.sin(ca)
        layers.append(f'<ellipse cx="{ex:.2f}" cy="{ey:.2f}" rx="{0.38 * R:.2f}" ry="{0.16 * R:.2f}" '
                      f'transform="rotate({math.degrees(ca) + 90:.1f} {ex:.2f} {ey:.2f})" fill="#F6FFF6" opacity="{a}" '
                      f'filter="{doc.blur(0.13 * R)}"/>')
    hx, hy = bx - 0.32 * R, by - 0.40 * R
    layers.append(f'<ellipse cx="{hx:.2f}" cy="{hy:.2f}" rx="{0.30 * R:.2f}" ry="{0.15 * R:.2f}" transform="rotate(-32 {hx:.2f} {hy:.2f})" '
                  f'fill="#FFFFFF" opacity="0.75" filter="{doc.blur(0.05 * R)}"/>')
    return f'<g clip-path="url(#{cid})" opacity="{morph ** 1.5:.3f}">{"".join(layers)}</g>'


def ripple(doc: Doc, tip, s, p, color=RING) -> str:
    """Click ripple from the hotspot; p in [0,1]."""
    if p <= 0 or p >= 1:
        return ""
    e = 1 - (1 - p) ** 3
    r = s * (5 + 57 * e)
    a = (1 - p) ** 1.3
    return (f'<circle cx="{tip[0]:.2f}" cy="{tip[1]:.2f}" r="{r:.2f}" fill="{color}" fill-opacity="{0.16 * a:.3f}" '
            f'stroke="{color}" stroke-width="{s * (1 + 3.2 * (1 - p)):.2f}" stroke-opacity="{0.95 * a:.3f}"/>'
            f'<circle cx="{tip[0]:.2f}" cy="{tip[1]:.2f}" r="{r + s * 2.2:.2f}" fill="none" stroke="#fff" '
            f'stroke-width="{s * 1.2:.2f}" stroke-opacity="{0.7 * a:.3f}"/>')


def click_rings(tip, s) -> str:
    """Two soft concentric rings at the hotspot: a frozen click, for the app icon."""
    out = []
    for r, a, w in ((15, 0.55, 2.2), (27, 0.28, 1.8)):
        out.append(f'<circle cx="{tip[0]:.1f}" cy="{tip[1]:.1f}" r="{r * s:.1f}" fill="none" stroke="{HALO}" '
                   f'stroke-opacity="{a}" stroke-width="{w * s:.1f}"/>')
    return "".join(out)


def target_ring(tip, s, a=1.0) -> str:
    return (f'<circle cx="{tip[0]:.2f}" cy="{tip[1]:.2f}" r="{26 * s:.2f}" fill="{RING}" fill-opacity="{0.10 * a:.3f}" '
            f'stroke="{RING}" stroke-opacity="{0.85 * a:.3f}" stroke-width="{2 * s:.2f}" stroke-dasharray="{5 * s:.2f} {4 * s:.2f}"/>'
            f'<circle cx="{tip[0]:.2f}" cy="{tip[1]:.2f}" r="{3 * s:.2f}" fill="{RING}" fill-opacity="{0.9 * a:.3f}"/>')


def badge(doc: Doc, tip, s, kind: str, pop=1.0, rot=AXIS) -> str:
    """Status badge riding on the cursor's right wing: 'done' (check) or 'needs' (!)."""
    if pop <= 0:
        return ""
    cx, cy = local(tip, s, 74, 26, rot)
    r = 15 * s * pop
    fill = "url(#green)" if kind == "done" else "url(#amber)"
    glow = GREEN if kind == "done" else AMBER
    if kind == "done":
        mark = (f'<path d="M{cx - 6.5 * s * pop:.2f},{cy + 0.5 * s * pop:.2f} l{4.5 * s * pop:.2f},{4.5 * s * pop:.2f} '
                f'l{8.5 * s * pop:.2f},{-9.5 * s * pop:.2f}" fill="none" stroke="#fff" stroke-width="{3.2 * s * pop:.2f}" '
                f'stroke-linecap="round" stroke-linejoin="round"/>')
    else:
        mark = (f'<path d="M{cx:.2f},{cy - 7 * s * pop:.2f} v{8.5 * s * pop:.2f}" stroke="#fff" stroke-width="{3.4 * s * pop:.2f}" '
                f'stroke-linecap="round"/><circle cx="{cx:.2f}" cy="{cy + 6.5 * s * pop:.2f}" r="{1.9 * s * pop:.2f}" fill="#fff"/>')
    return (f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r * 1.5:.2f}" fill="{glow}" opacity="0.45" filter="{doc.blur(6 * s)}"/>'
            f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r + 2.4 * s:.2f}" fill="#fff"/>'
            f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{fill}"/>{mark}')


# ----------------------------------------------------------------------------- name tag ("pill")
GLYPHS = {
    "agent": '<path d="M8 1.2 9.5 6.5 14.8 8 9.5 9.5 8 14.8 6.5 9.5 1.2 8 6.5 6.5Z" fill="currentColor" stroke="none"/>',
    "moving": '<path d="M2.5 8h10M8.8 4.2 12.6 8l-3.8 3.8"/>',
    "pointing": '<circle cx="8" cy="8" r="5.6"/><circle cx="8" cy="8" r="1.6" fill="currentColor" stroke="none"/>',
    "clicking": '<circle cx="8" cy="8" r="2.4" fill="currentColor" stroke="none"/><path d="M8 1.6v2.1M8 12.3v2.1M1.6 8h2.1M12.3 8h2.1M3.5 3.5l1.4 1.4M11.1 11.1l1.4 1.4M12.5 3.5l-1.4 1.4M4.9 11.1l-1.4 1.4"/>',
    "double": '<circle cx="8" cy="8" r="2.2" fill="currentColor" stroke="none"/><circle cx="8" cy="8" r="4.6"/><circle cx="8" cy="8" r="6.8" stroke-opacity=".55"/>',
    "right": '<path d="M3 4.3h10M3 8h10M3 11.7h6"/>',
    "drag": '<path d="M8 1.8v12.4M1.8 8h12.4M8 1.8 6 3.8M8 1.8l2 2M8 14.2l-2-2M8 14.2l2-2M1.8 8l2-2M1.8 8l2 2M14.2 8l-2-2M14.2 8l-2 2"/>',
    "scroll": '<path d="M4.6 6.2 8 2.8l3.4 3.4M4.6 9.8 8 13.2l3.4-3.4"/>',
    "typing": '<rect x="1.5" y="4" width="13" height="8.2" rx="2"/><path d="M4.4 6.9h.01M6.8 6.9h.01M9.2 6.9h.01M11.6 6.9h.01M5.4 9.7h5.2"/>',
    "thinking": '<circle cx="3.6" cy="8" r="1.5" fill="currentColor" stroke="none"/><circle cx="8" cy="8" r="1.5" fill="currentColor" stroke="none"/><circle cx="12.4" cy="8" r="1.5" fill="currentColor" stroke="none"/>',
    "done": '<path d="M3.2 8.4 6.6 11.6 12.9 4.6"/>',
    "needs": '<path d="M8 2.8v6.4" stroke-width="2.2"/><circle cx="8" cy="12.6" r="1.3" fill="currentColor" stroke="none"/>',
}

PILL_CSS = f"""
.pill{{position:absolute;display:inline-flex;align-items:center;gap:5px;padding:5px 10px 5px 8px;border-radius:999px;
 color:#0C3B20;font:600 12px/1.25 {FONT};white-space:nowrap;transform-origin:0 0;
 background:linear-gradient(180deg,#C9FBCF,#8BEB95);
 box-shadow:0 0 0 1.5px rgba(255,255,255,.95),0 0 0 2.25px rgba(15,90,46,.45),0 5px 14px rgba(15,90,46,.28)}}
.pill svg{{width:13px;height:13px;fill:none;stroke:currentColor;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round;flex:none}}
.pill.done{{background:linear-gradient(180deg,#188A45,#126B35);color:#fff;box-shadow:0 0 0 1.5px rgba(255,255,255,.92),0 5px 14px rgba(18,107,53,.4)}}
.pill.needs{{background:linear-gradient(180deg,#FCD34D,#F59E0B);color:#3B2300;box-shadow:0 0 0 1.5px rgba(255,255,255,.92),0 5px 14px rgba(245,158,11,.4)}}
"""


def pill(tip, s, kind, text, *, opacity=1.0, pop=1.0, cls="", zoom=None) -> str:
    x, y = local(tip, s, 40, 92)
    z = (zoom or s / 0.62) * (0.9 + 0.1 * pop)
    return (f'<div class="pill {cls}" style="left:{x:.1f}px;top:{y:.1f}px;opacity:{opacity:.3f};transform:scale({z:.4f})">'
            f'<svg viewBox="0 0 16 16">{GLYPHS[kind]}</svg><span>{text}</span></div>')


# ----------------------------------------------------------------------------- rendering
_tls = threading.local()
_counter = iter(range(10**9))
_lock = threading.Lock()


def _profile_dir() -> str:
    if not hasattr(_tls, "dir"):
        with _lock:
            n = next(_counter)
        _tls.dir = tempfile.mkdtemp(prefix=f"wa-chrome-{n}-")
    return _tls.dir


def page(body: str, w: int, h: int, doc: Doc, bg="transparent", extra_css="") -> str:
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;padding:0;width:{w}px;height:{h}px;overflow:hidden;background:{bg};-webkit-font-smoothing:antialiased}}
.abs{{position:absolute;left:0;top:0}}
{PILL_CSS}{extra_css}</style></head><body>{doc.defs()}{body}</body></html>"""


def render(html: str, out: Path, w: int, h: int, dsf: float = 2.0) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
        f.write(html)
        src = f.name
    try:
        for attempt in range(4):  # headless Chrome occasionally hangs; retry with a fresh profile
            try:
                subprocess.run(
                    [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                     "--default-background-color=00000000", f"--user-data-dir={_profile_dir()}",
                     f"--force-device-scale-factor={dsf}", f"--window-size={w},{h}",
                     f"--screenshot={out}", f"file://{src}"],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40,
                )
                break
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
                if attempt == 3:
                    raise
                del _tls.dir
    finally:
        os.unlink(src)
    return out


# ----------------------------------------------------------------------------- app icon
def icon_html(theme: str) -> tuple[str, int, int]:
    W = H = 1024
    doc = Doc()
    s = 4.75
    # centre the cursor body optically (slightly up/left of the bounding-box centre)
    x0, y0, x1, y1 = cursor_bbox((0, 0), s)
    tip = (512 - (x0 + x1) / 2 - 6, 512 - (y0 + y1) / 2 - 4)
    if theme == "dark":
        bg = """<linearGradient id="ibg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#0E1A4A"/><stop offset="1" stop-color="#060B24"/></linearGradient>
<radialGradient id="iglow" cx="0.5" cy="0.47" r="0.55"><stop offset="0" stop-color="#2F6BFF" stop-opacity="0.55"/><stop offset="0.6" stop-color="#2F6BFF" stop-opacity="0.08"/><stop offset="1" stop-color="#2F6BFF" stop-opacity="0"/></radialGradient>"""
        edge = "rgba(255,255,255,.10)"
    else:
        bg = """<linearGradient id="ibg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFFFFF"/><stop offset="1" stop-color="#E6EDFB"/></linearGradient>
<radialGradient id="iglow" cx="0.5" cy="0.47" r="0.55"><stop offset="0" stop-color="#5B92FF" stop-opacity="0.30"/><stop offset="1" stop-color="#5B92FF" stop-opacity="0"/></radialGradient>"""
        edge = "rgba(15,30,80,.08)"
    # macOS icon grid: 824px squircle-ish rounded rect inside 1024, with a soft drop shadow
    sq = '<rect x="100" y="100" width="824" height="824" rx="185" ry="185"'
    body = f"""<svg class="abs" width="{W}" height="{H}" viewBox="0 0 {W} {H}"><defs>{bg}
<clipPath id="sq">{sq}/></clipPath></defs>
{sq} fill="#000" opacity="{0.35 if theme == 'dark' else 0.18}" transform="translate(0 12)" filter="{doc.blur(14)}"/>
{sq} fill="url(#ibg)"/>
<g clip-path="url(#sq)">
  <rect x="100" y="100" width="824" height="824" fill="url(#iglow)"/>
  {click_rings(tip, s)}
  {cursor_svg(doc, tip, s, glow=1.25)}
</g>
{sq} fill="none" stroke="{edge}" stroke-width="2"/>
</svg>"""
    return page(body, W, H, doc), W, H


def cursor_only_html(size: int, glow=1.0) -> tuple[str, tuple[float, float]]:
    """Transparent square with the cursor centred; returns html and hotspot (CSS px)."""
    doc = Doc()
    pad = 0.24 if glow > 0 else 0.06
    s = size * (1 - 2 * pad) / 100.0
    x0, y0, x1, y1 = cursor_bbox((0, 0), s)
    tip = (size / 2 - (x0 + x1) / 2, size / 2 - (y0 + y1) / 2)
    svg = f'<svg class="abs" width="{size}" height="{size}">{cursor_svg(doc, tip, s, glow=glow, halo=glow > 0)}</svg>'
    return page(svg, size, size, doc), tip


# ----------------------------------------------------------------------------- action states
STATES = [
    ("idle", "Idle", "Soft breathing halo. The tag says the agent is driving, not you."),
    ("hover", "Pointing", "Grows 6%, halo brightens, a target ring marks the exact hotspot."),
    ("click", "Click", "A quick 0.9× press and a ripple from the tip."),
    ("double", "Double-click", "Two quick ripples, one after the other."),
    ("right", "Right-click", "Ripple, then the menu it opened."),
    ("drag", "Drag", "A dashed trail back to where the drag started."),
    ("scroll", "Scroll", "Wheel capsule shows which way it is scrolling."),
    ("type", "Type", "Cursor parks at the field; caret and tag show typing."),
    ("think", "Thinking", "Forges into a glowing ball that spins while the agent works, then unfolds onto the same hotspot."),
    ("done", "Done", "Green check pops in on the cursor."),
    ("needs", "Needs you", "Amber tag hands control back to you."),
]


def state_fragment(doc: Doc, key: str, W: int, H: int, dark: bool) -> str:
    s = 0.62
    tip = (W * 0.42, H * 0.30)
    under, over, html = [], [], []
    glow, press = 1.0, 1.0
    shape_kw = {}
    field_bg = "#151B2E" if dark else "#fff"
    field_bd = "rgba(255,255,255,.14)" if dark else "#D5DCEA"
    field_fg = "#E8ECF6" if dark else "#0F172A"
    if key == "idle":
        html.append(pill(tip, s, "agent", "Agent"))
    elif key == "hover":
        glow, s = 1.35, s * 1.06
        under.append(target_ring(tip, s))
        html.append(pill(tip, s, "pointing", "Pointing"))
    elif key == "click":
        press = 0.9
        under.append(ripple(doc, tip, s, 0.38) + ripple(doc, tip, s, 0.78))
        html.append(pill(tip, s * press, "clicking", "Clicking"))
    elif key == "double":
        press = 0.92
        under.append(ripple(doc, tip, s, 0.22) + ripple(doc, tip, s, 0.55) + ripple(doc, tip, s, 0.86))
        html.append(pill(tip, s * press, "double", "Double-clicking"))
    elif key == "right":
        tip = (W * 0.50, H * 0.24)
        under.append(ripple(doc, tip, s, 0.5))
        menu_bg = "rgba(30,36,56,.96)" if dark else "rgba(255,255,255,.98)"
        items = "".join(
            f'<div style="padding:5px 10px;border-radius:5px;{f"background:{UI_BLUE};color:#fff" if i == 1 else ""}">{t}</div>'
            for i, t in enumerate(["Open", "Copy link", "Inspect"]))
        html.append(f'<div style="position:absolute;left:{tip[0] - 132:.0f}px;top:{tip[1] + 10:.0f}px;width:118px;padding:4px;'
                    f'border-radius:9px;background:{menu_bg};color:{field_fg};font:500 12px/1.2 {FONT};'
                    f'box-shadow:0 0 0 1px {field_bd},0 10px 28px rgba(0,0,0,.22)">{items}</div>')
        html.append(pill(tip, s, "right", "Right-clicking"))
    elif key == "drag":
        tip = (W * 0.60, H * 0.27)
        ox, oy = W * 0.16, H * 0.62
        cx, cy = (ox + tip[0]) / 2 - 10, oy - 6
        under.append(f'<path d="M{ox:.1f},{oy:.1f} Q{cx:.1f},{cy:.1f} {tip[0]:.1f},{tip[1]:.1f}" fill="none" stroke="{RING}" '
                     f'stroke-width="2.4" stroke-dasharray="1 7" stroke-linecap="round" stroke-opacity=".85"/>')
        under.append(f'<circle cx="{ox:.1f}" cy="{oy:.1f}" r="7" fill="{RING}" fill-opacity=".15" stroke="{RING}" stroke-width="2"/>')
        html.append(f'<div style="position:absolute;left:{tip[0] - 50:.0f}px;top:{tip[1] - 8:.0f}px;width:56px;height:44px;'
                    f'border-radius:9px;background:{field_bg};box-shadow:0 0 0 1px {field_bd},0 12px 26px rgba(0,0,0,.18);'
                    f'transform:rotate(-6deg);opacity:.95;display:flex;align-items:center;justify-content:center">'
                    f'<svg width="22" height="22" viewBox="0 0 16 16" fill="none" stroke="{UI_BLUE}" stroke-width="1.5" stroke-linejoin="round">'
                    f'<path d="M4 1.8h5.2L12.5 5v9.2H4z"/><path d="M9 1.8V5.3h3.5"/></svg></div>')
        html.append(pill(tip, s, "drag", "Dragging"))
    elif key == "scroll":
        tip = (W * 0.50, H * 0.30)
        x, y = tip[0] - 52, tip[1] - 30
        html.append(f'<div style="position:absolute;left:{x:.0f}px;top:{y:.0f}px;width:26px;height:62px;border-radius:13px;'
                    f'background:{field_bg};box-shadow:0 0 0 1.5px {RING},0 0 14px rgba(111,228,138,.5);display:flex;'
                    f'flex-direction:column;align-items:center;justify-content:space-between;padding:6px 0;box-sizing:border-box">'
                    f'<svg width="14" height="10" viewBox="0 0 14 10" fill="none" stroke="{RING}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" opacity=".35"><path d="M2 8l5-5 5 5"/></svg>'
                    f'<div style="width:4px;height:10px;border-radius:2px;background:{RING}"></div>'
                    f'<svg width="14" height="10" viewBox="0 0 14 10" fill="none" stroke="{RING}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 2l5 5 5-5"/></svg></div>')
        html.append(pill(tip, s, "scroll", "Scrolling"))
    elif key == "type":
        tip = (W * 0.62, H * 0.30)
        html.append(f'<div style="position:absolute;left:{tip[0] - 196:.0f}px;top:{tip[1] - 22:.0f}px;width:204px;height:40px;'
                    f'border-radius:10px;background:{field_bg};box-shadow:0 0 0 1px {field_bd},0 0 0 4px rgba(59,123,255,.25);'
                    f'display:flex;align-items:center;padding:0 12px;box-sizing:border-box;font:500 14px/1 {FONT};color:{field_fg}">'
                    f'Book a table<span style="display:inline-block;width:2px;height:18px;background:{UI_BLUE};margin-left:2px;border-radius:1px"></span></div>')
        html.append(pill(tip, s, "typing", "Typing"))
    elif key == "think":
        glow = 1.3
        shape_kw = dict(morph=1.0, spin=math.radians(40), wob=0.035)
        # filmstrip of the forge along the bottom: cursor -> ball
        y = H * 0.76
        for k, m in enumerate((0.0, 0.35, 0.7, 1.0)):
            x = W * 0.16 + k * 66
            under.append(cursor_svg(doc, (x, y), 0.26, glow=0.7, morph=ease(m), spin=m * 2.4, wob=0.035 * m))
            if k < 3:
                cx = x + 44
                under.append(f'<path d="M{cx - 3:.1f},{y + 8:.1f} l5,5 -5,5" fill="none" stroke="#94A3B8" stroke-width="1.6" '
                             f'stroke-linecap="round" stroke-linejoin="round"/>')
        html.append(pill(tip, s, "thinking", "Thinking"))
    elif key == "done":
        over.append(badge(doc, tip, s, "done"))
        html.append(pill(tip, s, "done", "Done", cls="done"))
    elif key == "needs":
        over.append(badge(doc, tip, s, "needs"))
        html.append(pill(tip, s, "needs", "Needs you", cls="needs"))
    svg = (f'<svg class="abs" width="{W}" height="{H}">{"".join(under)}'
           f'{cursor_svg(doc, tip, s, glow=glow, press=press, **shape_kw)}{"".join(over)}</svg>')
    # DOM order: field/menu/chip, then cursor svg on top, then the tag
    back = [h for h in html if 'class="pill' not in h]
    front = [h for h in html if 'class="pill' in h]
    return "".join(back) + svg + "".join(front)


def sheet_html(dark: bool) -> tuple[str, int, int]:
    doc = Doc()
    cw, ch, cap, gap, m, head = 330, 250, 64, 18, 44, 112
    cols = 4
    W = m * 2 + cols * cw + (cols - 1) * gap
    rows = 3
    H = head + m + rows * (ch + cap) + (rows - 1) * gap
    page_bg = "#0A0E1C" if dark else "#F3F5FA"
    cell_bg = "#121829" if dark else "#FFFFFF"
    cell_bd = "rgba(255,255,255,.07)" if dark else "rgba(15,23,42,.07)"
    fg, muted = ("#EEF2FF", "#8A93AD") if dark else ("#0F172A", "#5B647A")
    dots = "rgba(255,255,255,.06)" if dark else "rgba(15,23,42,.06)"
    cells = []
    for i, (key, name, desc) in enumerate(STATES + [("sizes", "Sizes", "Same shape from 16 px to 64 px. Hotspot stays on the tip.")]):
        r, c = divmod(i, cols)
        x = m + c * (cw + gap)
        y = head + r * (ch + cap + gap)
        if key == "sizes":
            inner = []
            xs = 46
            for sz in (16, 24, 32, 48, 64):
                ss = sz / 100
                inner.append(cursor_svg(doc, (xs, 96), ss, glow=1.0))
                inner.append(f'<text x="{xs + 10:.0f}" y="190" fill="{muted}" font-family="{FONT}" font-size="12" text-anchor="middle">{sz}</text>')
                xs += sz * 0.9 + 26
            content = f'<svg class="abs" width="{cw}" height="{ch}">{"".join(inner)}</svg>'
        else:
            content = state_fragment(doc, key, cw, ch, dark)
        cells.append(f'''<div style="position:absolute;left:{x}px;top:{y}px;width:{cw}px">
<div style="position:relative;width:{cw}px;height:{ch}px;border-radius:18px;background:{cell_bg};box-shadow:0 0 0 1px {cell_bd}{', 0 1px 2px rgba(15,23,42,.04)' if not dark else ''};
 background-image:radial-gradient({dots} 1px,transparent 1px);background-size:16px 16px;overflow:hidden">{content}</div>
<div style="padding:12px 4px 0;font:600 14px/1.2 {FONT};color:{fg}">{name}</div>
<div style="padding:4px 4px 0;font:400 12px/1.35 {FONT};color:{muted}">{desc}</div></div>''')
    header = f'''<div style="position:absolute;left:{m}px;top:38px;font:700 26px/1 {FONT};color:{fg};letter-spacing:-.4px">WorkAgent cursor</div>
<div style="position:absolute;left:{m}px;top:74px;font:400 14px/1.2 {FONT};color:{muted}">Every action the agent takes is visible: shape, motion, glyph and a plain-word tag.</div>'''
    return page(header + "".join(cells), W, H, doc, bg=page_bg), W, H


# ----------------------------------------------------------------------------- animated demo
# Motion model
#   * Each move follows a minimum-jerk profile (how human reaching movements are timed) along a
#     gentle arc, with its duration set by Fitts's law, so long moves take longer but not linearly.
#   * The tip follows that path through a stiff, near-critically damped spring, so the hotspot
#     lands exactly where it is aimed.
#   * The tip is a pivot. The body is a rigid piece hanging from it, pushed at its centre of mass
#     by drag (-c*v) and by inertia (-m*a): torque = r x (-c*v - m*a). Moving right therefore
#     twists it clockwise, so it trails behind the direction of travel for the whole move; on the
#     stop inertia gives a small forward settle, and a restoring spring always returns it to the
#     exact resting angle it started with. Clicks stay precise because the pivot never moves.
#   * The name tag hangs off the cursor on a softer spring with an 18 px tether: it trails a
#     little during fast moves and swings back into place when the cursor stops.
#   * Click press, badge pop and tag pop are springs too; glow and motion blur scale with speed.
#   * Everything is simulated at 1 kHz and sampled per frame, so it is frame-rate independent.
import random


def ease(t):
    t = max(0.0, min(1.0, t))
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def seg(t, a, b):
    return max(0.0, min(1.0, (t - a) / (b - a)))


def lerp(a, b, u):
    return a + (b - a) * u


def mix_hex(c1, c2, u):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(lerp(x, y, u)):02x}" for x, y in zip(a, b))


def min_jerk(u):
    u = max(0.0, min(1.0, u))
    return u ** 3 * (10 - 15 * u + 6 * u * u)


def spring_step(dt, freq, zeta):
    """Unit step response of a damped spring (0 -> 1, may overshoot)."""
    if dt <= 0:
        return 0.0
    w = 2 * math.pi * freq
    if zeta >= 1:
        return 1 - (1 + w * dt) * math.exp(-w * dt)
    wd = w * math.sqrt(1 - zeta * zeta)
    return 1 - math.exp(-zeta * w * dt) * (math.cos(wd * dt) + zeta * w / wd * math.sin(wd * dt))


def fitts(d):
    return 0.30 + 0.15 * math.log2(1 + d / 36)


def arc_point(p0, p1, u, bend):
    mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    cx, cy = mx - dy * bend, my + dx * bend
    return ((1 - u) ** 2 * p0[0] + 2 * (1 - u) * u * cx + u ** 2 * p1[0],
            (1 - u) ** 2 * p0[1] + 2 * (1 - u) * u * cy + u ** 2 * p1[1])


DEMO_W, DEMO_H, FPS = 960, 600, 50
SWING_HZ, SWING_DAMP = 2.4, 0.36   # body's natural swing frequency and damping ratio
SWING_GAIN = 0.008                 # inertia: torque per px/s^2 of tip acceleration (= m*L/I)
SWING_DRAG = 0.08                  # drag: torque per px/s of tip velocity (= c*L/I)
SWING_MAX = math.radians(38)       # soft limit so it always reads as a pointer


FORGE = 0.45        # seconds to forge into the ball, and to unfold back
SPIN_TURNS = 3      # whole turns while thinking: the unfold lands on the exact resting angle


def spin_at(t):
    """Ball spin angle: ramps up while forging, steady while thinking, constant deceleration while unfolding,
    timed so it stops after exactly SPIN_TURNS turns."""
    th0, th1 = TL["think"]
    w = 2 * math.pi * SPIN_TURNS / (th1 - th0)
    if t <= th0:
        return 0.0
    if t <= th0 + FORGE:
        u = (t - th0) / FORGE
        f = u ** 4 if u < 0.5 else u + (2 - 2 * u) ** 4 / 16 - 0.5   # integral of the ease curve
        return w * FORGE * f
    if t <= th1:
        return w * FORGE / 2 + w * (t - th0 - FORGE)
    s_ = min(t - th1, FORGE)
    return w * (th1 - th0 - FORGE / 2) + w * s_ - w * s_ * s_ / (2 * FORGE)


def forge_at(t):
    """(morph, spin, wob, pulse, press multiplier) for the thinking animation."""
    th0, th1 = TL["think"]
    if t < th0 - 0.1 or t > th1 + FORGE + 0.3:
        return 0.0, 0.0, 0.0, 1.0, 1.0
    morph = ease(seg(t, th0, th0 + FORGE)) if t < th1 else 1 - ease(seg(t, th1, th1 + FORGE))
    spin = spin_at(t)
    wob = 0.04 * morph ** 3
    pulse = 1 + 0.035 * math.sin(2 * math.pi * (t - th0) / 0.55) * morph ** 2       # the ball breathes
    pulse -= 0.07 * math.sin(math.pi * seg(t, th0 - 0.08, th0 + 0.14))              # gathers before forging
    press = 1 + 0.07 * math.sin(math.pi * seg(t, th1 + FORGE * 0.7, th1 + FORGE + 0.25))  # lands with a bounce
    return morph, spin, wob, pulse, press


def body_angle(th):
    dev = th - AXIS
    return AXIS + SWING_MAX * math.tanh(dev / SWING_MAX)
START = (330, 540)
FIELD_PT = (520, 252)
BTN_PT = (716, 250)
BTN_RECT = (668, 226, 774, 276)  # x0, y0, x1, y1 on the canvas
TEXT = "Book a table for 2 at 7:30"


def build_timeline():
    tl = {}
    t = 0.55
    d1 = fitts(math.dist(START, FIELD_PT))
    tl["moves"] = [(t, d1, START, FIELD_PT, 0.16)]
    t += d1 + 0.18
    tl["click1"] = t
    t += 0.34
    rng = random.Random(7)
    keys = []
    for ch in TEXT:
        keys.append(t)
        t += rng.uniform(0.045, 0.085) + (0.07 if ch == " " else 0.0)
    tl["keys"] = keys
    tl["type_end"] = t
    t += 0.28
    d2 = fitts(math.dist(FIELD_PT, BTN_PT))
    tl["moves"].append((t, d2, FIELD_PT, BTN_PT, -0.10))
    t += d2 + 0.32
    tl["click2"] = t
    tl["think"] = (t + 0.26, t + 0.26 + 1.8)
    tl["done"] = t + 0.26 + 1.8
    t = tl["done"] + 1.15
    d3 = fitts(math.dist(BTN_PT, START))
    tl["moves"].append((t, d3, BTN_PT, START, 0.14))
    tl["back"] = t
    tl["dur"] = t + d3 + 1.0
    return tl


TL = build_timeline()
DUR = TL["dur"]


def target_at(t):
    """Where the 'hand' wants the cursor to be: min-jerk along an arc."""
    pos = START
    for t0, d, a, b, bend in TL["moves"]:
        if t < t0:
            break
        pos = arc_point(a, b, min_jerk((t - t0) / d), bend) if t < t0 + d else b
    return pos


def simulate():
    """1 kHz spring simulation of cursor position, tag position, press scale, hover glow, body swing."""
    dt = 0.001
    n = int(DUR / dt) + 2
    # cursor follows target (stiff), tag follows cursor (soft)
    cw, cz = 2 * math.pi * 6.0, 0.85
    tw, tz = 2 * math.pi * 7.0, 0.55
    tether = 18.0  # the tag never drifts more than this from where it belongs
    pw, pz = 2 * math.pi * 9.0, 0.38
    x, y, vx, vy = *START, 0.0, 0.0
    tx, ty, tvx, tvy = *START, 0.0, 0.0
    p, pv = 1.0, 0.0
    hover = 0.0
    ang, angv = 0.0, 0.0
    th, thv = AXIS, 0.0            # body angle about the tip, and its angular velocity
    rw, rz = 2 * math.pi * SWING_HZ, SWING_DAMP
    clicks = (TL["click1"], TL["click2"])
    out = []
    for i in range(n):
        t = i * dt
        gx, gy = target_at(t)
        ax = cw * cw * (gx - x) - 2 * cz * cw * vx
        ay = cw * cw * (gy - y) - 2 * cz * cw * vy
        vx += ax * dt; vy += ay * dt; x += vx * dt; y += vy * dt
        # torque on the body from the pivot's acceleration, plus restoring spring and damping
        a_perp = 9000 * math.tanh((math.cos(th) * ay - math.sin(th) * ax) / 9000)
        v_perp = 2500 * math.tanh((math.cos(th) * vy - math.sin(th) * vx) / 2500)
        tha = -rw * rw * (th - AXIS) - 2 * rz * rw * thv - SWING_GAIN * a_perp - SWING_DRAG * v_perp
        thv += tha * dt; th += thv * dt
        bx = tw * tw * (x - tx) - 2 * tz * tw * tvx
        by = tw * tw * (y - ty) - 2 * tz * tw * tvy
        tvx += bx * dt; tvy += by * dt; tx += tvx * dt; ty += tvy * dt
        sep = math.hypot(tx - x, ty - y)
        if sep > tether:
            tx, ty = x + (tx - x) * tether / sep, y + (ty - y) * tether / sep
            tvx, tvy = vx, vy
        pt = 0.84 if any(c <= t < c + 0.075 for c in clicks) else 1.0
        pa = pw * pw * (pt - p) - 2 * pz * pw * pv
        pv += pa * dt; p += pv * dt
        inside = BTN_RECT[0] <= x <= BTN_RECT[2] and BTN_RECT[1] <= y <= BTN_RECT[3]
        hover += ((1.0 if inside else 0.0) - hover) * (1 - math.exp(-dt / 0.06))
        th0, th1 = TL["think"]
        want = (2 * math.pi / 0.8) * ease(seg(t, th0, th0 + 0.4)) * (1 - ease(seg(t, th1 - 0.15, th1 + 0.1)) * 0.6)
        angv += (want - angv) * (1 - math.exp(-dt / 0.05))
        ang += angv * dt
        out.append((x, y, vx, vy, tx, ty, p, hover, ang, th))
    return out


_SIM = None


def sim_at(t):
    global _SIM
    if _SIM is None:
        _SIM = simulate()
    i = max(0, min(len(_SIM) - 1, int(round(t * 1000))))
    return _SIM[i]


def tag_for(t):
    keys = TL["keys"]
    m1, m2, m3 = TL["moves"]
    states = [
        (-10.0, ("agent", "Agent", "")),
        (m1[0], ("moving", "Moving to search", "")),
        (TL["click1"], ("clicking", "Clicking", "")),
        (keys[0], ("typing", "Typing", "")),
        (m2[0], ("moving", "Moving to Book", "")),
        (m2[0] + m2[1] - 0.05, ("pointing", "Pointing", "")),
        (TL["click2"], ("clicking", "Clicking", "")),
        (TL["think"][0], ("thinking", "Thinking", "")),
        (TL["done"] + FORGE * 0.6, ("done", "Done", "done")),
        (m3[0], ("agent", "Agent", "")),
    ]
    cur, since = states[0][1], 0.0
    for t0, st in states:
        if t >= t0:
            cur, since = st, t0
    return cur, t - since


def demo_frame(t: float) -> str:
    doc = Doc()
    s = 0.4
    x, y, vx, vy, tx, ty, press, hover, ang, th = sim_at(t)
    tip = (x, y)
    rot = body_angle(th)
    speed = math.hypot(vx, vy)
    sp = min(1.0, speed / 1600)
    under, over = [], []

    # glow: slow breathing + speed + hover + a soft blip on each keystroke
    glow = 1.0 + 0.10 * math.sin(2 * math.pi * t / 1.8) + 0.35 * sp + 0.30 * hover
    last_key = max([k for k in TL["keys"] if k <= t], default=-9)
    glow += 0.16 * math.exp(-(t - last_key) / 0.09)

    for c in (TL["click1"], TL["click2"]):
        under.append(ripple(doc, tip, s, seg(t, c + 0.02, c + 0.62)))

    # motion blur: sub-frame ghosts, only as strong as the speed
    trail = ""
    if sp > 0.04:
        for k in range(6, 0, -1):
            g = sim_at(t - k * 0.0045)
            trail += cursor_svg(doc, (g[0], g[1]), s, glow=0.55, opacity=0.26 * sp * (1 - k / 7), rim=False,
                                rot=body_angle(g[9]))

    morph, spin, wob, pulse, land = forge_at(t)
    press *= land
    glow += 0.3 * morph
    td = TL["done"]
    if td + FORGE * 0.8 <= t:
        popb = max(0.0, spring_step(t - td - FORGE * 0.8, 4.2, 0.42))
        fade = 1 - ease(seg(t, TL["back"], TL["back"] + 0.3))
        if fade > 0:
            over.append(f'<g opacity="{fade:.3f}">{badge(doc, tip, s, "done", popb, rot)}</g>')

    # --- mock UI, every change eased
    c1, c2 = TL["click1"], TL["click2"]
    m2 = TL["moves"][1]
    back = TL["back"]
    focus = ease(seg(t, c1 + 0.04, c1 + 0.20)) * (1 - ease(seg(t, m2[0] + 0.15, m2[0] + 0.4)))
    n_chars = sum(1 for k in TL["keys"] if k <= t)
    typed = TEXT[:n_chars] if n_chars else ""
    reset = ease(seg(t, back + 0.15, back + 0.55))
    if t >= back:
        typed = TEXT
    typing = TL["keys"][0] <= t < TL["type_end"] + 0.1
    caret = focus * (1.0 if typing else max(0.0, min(1.0, 0.5 + 0.9 * math.cos(2 * math.pi * (t - c1) / 1.05))))
    btn_press = max(0.0, 1 - press) / 0.16
    busy = ease(seg(t, c2 + 0.08, c2 + 0.25)) * (1 - ease(seg(t, td + 0.1, td + 0.3)))
    res_u = t - td - FORGE * 0.6
    res_a = ease(seg(res_u, 0, 0.3)) * (1 - reset)
    res_y = (1 - spring_step(res_u, 3.2, 0.7)) * 14 if res_u > 0 else 14

    ring = f"0 0 0 {4 * focus:.2f}px rgba(59,123,255,{0.18 * focus:.3f})"
    border = mix_hex("#D5DCEA", "#3B7BFF", focus)
    btn_bg = mix_hex("#0F172A", "#24324F", hover)
    dots = "".join(f'<circle cx="{4 + 7 * k}" cy="5" r="2.4" fill="#fff" opacity="{0.35 + 0.65 * max(0.0, math.sin(2 * math.pi * (t / 0.9 - k / 6))):.3f}"/>'
                   for k in range(3))
    spinner = f'<svg width="22" height="10" viewBox="0 0 22 10" style="position:absolute;opacity:{busy:.3f}">{dots}</svg>'
    placeholder_a = 1.0 if not typed else reset
    text_a = 0.0 if not typed else 1 - reset
    ui = f"""
<div style="position:absolute;left:0;top:0;width:{DEMO_W}px;height:{DEMO_H}px;
 background:radial-gradient(1200px 500px at 50% -10%,#FFFFFF,#E7ECF7 60%,#DCE3F2)"></div>
<div style="position:absolute;left:150px;top:92px;width:660px;height:400px;border-radius:18px;background:#fff;
 box-shadow:0 0 0 1px rgba(15,23,42,.06),0 30px 60px -20px rgba(30,41,80,.25),0 8px 20px rgba(30,41,80,.08)">
  <div style="height:44px;display:flex;align-items:center;gap:8px;padding:0 16px;border-bottom:1px solid #EEF1F6">
    <span style="width:12px;height:12px;border-radius:6px;background:#FF5F57"></span>
    <span style="width:12px;height:12px;border-radius:6px;background:#FEBC2E"></span>
    <span style="width:12px;height:12px;border-radius:6px;background:#28C840"></span>
    <span style="flex:1;text-align:center;font:600 13px/1 {FONT};color:#6B7280;margin-right:52px">Reservations</span>
  </div>
  <div style="padding:30px 36px 0;font:700 22px/1.1 {FONT};color:#0F172A;letter-spacing:-.3px">Where to tonight?</div>
  <div style="padding:8px 36px 0;font:400 14px/1.3 {FONT};color:#6B7280">Describe what you want. WorkAgent handles the rest.</div>
  <div style="position:absolute;left:36px;top:134px;width:470px;height:50px;border-radius:12px;box-sizing:border-box;
   background:#fff;border:1px solid {border};box-shadow:{ring};font:500 15px/1 {FONT}">
   <span style="position:absolute;left:16px;top:17px;color:#9AA3B5;opacity:{placeholder_a:.3f}">Ask anything…</span>
   <span style="position:absolute;left:16px;top:17px;color:#0F172A;opacity:{text_a:.3f};display:inline-flex;align-items:center">{typed}<span
     style="display:inline-block;width:2px;height:20px;margin:-3px 0 0 1px;border-radius:1px;background:#3B7BFF;opacity:{caret:.3f}"></span></span>
  </div>
  <div style="position:absolute;left:518px;top:134px;width:106px;height:50px;border-radius:12px;background:{btn_bg};
   transform:scale({1 - 0.06 * min(1.0, btn_press):.4f});display:flex;align-items:center;justify-content:center;
   font:600 15px/1 {FONT};color:#fff;box-shadow:0 6px 16px rgba(15,23,42,{0.25 + 0.1 * hover:.3f})">
   <span style="opacity:{1 - busy:.3f}">Book</span>{spinner}</div>
  <div style="position:absolute;left:36px;top:206px;width:588px;height:64px;border-radius:14px;background:#F0FDF4;
   border:1px solid #BBF7D0;display:flex;align-items:center;gap:12px;padding:0 16px;box-sizing:border-box;opacity:{res_a:.3f};
   transform:translateY({res_y:.2f}px)">
    <span style="width:30px;height:30px;border-radius:15px;background:#22C55E;display:flex;align-items:center;justify-content:center">
      <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M3.2 8.4 6.6 11.6 12.9 4.6"/></svg></span>
    <span style="font:600 15px/1.25 {FONT};color:#14532D">Table for 2 booked<br><span style="font-weight:400;color:#3F7A55;font-size:13px">Tonight at 7:30 PM · Confirmation sent</span></span>
  </div>
  <div style="position:absolute;left:36px;right:36px;top:296px;display:flex;gap:10px">
    {''.join('<div style="flex:1;height:72px;border-radius:12px;background:#F5F7FB"></div>' for _ in range(3))}
  </div>
</div>"""
    svg = (f'<svg class="abs" width="{DEMO_W}" height="{DEMO_H}">{trail}{"".join(under)}'
           f'{cursor_svg(doc, tip, s, glow=glow, press=press, rot=rot, morph=morph, spin=spin, wob=wob, pulse=pulse)}'
           f'{"".join(over)}</svg>')
    (kind, text, cls), age = tag_for(t)
    pop = spring_step(age, 5.5, 0.55)
    tag_html = pill((tx, ty), s, kind, text, opacity=min(1.0, 0.2 + age / 0.12), pop=pop, cls=cls, zoom=1.0)
    return page(ui + svg + tag_html, DEMO_W, DEMO_H, doc, bg="#E7ECF7")


# ----------------------------------------------------------------------------- main
def make_icns(src_png: Path, out_icns: Path):
    iconset = out_icns.with_suffix(".iconset")
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir()
    im = Image.open(src_png).convert("RGBA")
    for base in (16, 32, 128, 256, 512):
        for mult in (1, 2):
            px = base * mult
            name = f"icon_{base}x{base}{'@2x' if mult == 2 else ''}.png"
            im.resize((px, px), Image.LANCZOS).save(iconset / name)
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out_icns)], check=True)
    shutil.rmtree(iconset)


def main(argv):
    only = set(argv[1:])
    want = lambda k: not only or k in only
    pool = ThreadPoolExecutor(max_workers=6)
    jobs = []

    if want("icon"):
        for theme in ("dark", "light"):
            html, w, h = icon_html(theme)
            jobs.append(pool.submit(render, html, OUT / f"icon/app-icon-{theme}.png", w, h, 1.0))

    if want("cursor"):
        html, hot = cursor_only_html(1024)
        jobs.append(pool.submit(render, html, OUT / "icon/cursor-1024.png", 1024, 1024, 1.0))
        # actual pointer images: 32pt @1x/@2x with a small halo; hotspot written alongside
        for pt in (32, 48):
            html, hot = cursor_only_html(pt, glow=0.0)
            jobs.append(pool.submit(render, html, OUT / f"pointer/pointer-{pt}.png", pt, pt, 1.0))
            jobs.append(pool.submit(render, html, OUT / f"pointer/pointer-{pt}@2x.png", pt, pt, 2.0))
            (OUT / "pointer").mkdir(parents=True, exist_ok=True)
            (OUT / f"pointer/pointer-{pt}.hotspot.txt").write_text(f"{hot[0]:.1f}, {hot[1]:.1f}  (points, from top-left)\n")
        for pt in (64,):
            html, hot = cursor_only_html(pt, glow=1.0)
            jobs.append(pool.submit(render, html, OUT / f"pointer/pointer-glow-{pt}@2x.png", pt, pt, 2.0))
            (OUT / f"pointer/pointer-glow-{pt}.hotspot.txt").write_text(f"{hot[0]:.1f}, {hot[1]:.1f}  (points, from top-left)\n")

    if want("states"):
        for dark in (False, True):
            html, w, h = sheet_html(dark)
            jobs.append(pool.submit(render, html, OUT / f"actions-{'dark' if dark else 'light'}.png", w, h, 2.0))
        for key, *_ in STATES:
            doc = Doc()
            frag = state_fragment(doc, key, 330, 250, dark=False)
            jobs.append(pool.submit(render, page(frag, 330, 250, doc), OUT / f"states/{key}.png", 330, 250, 2.0))

    frames_dir = None
    if want("demo"):
        # WA_FRAMES=<dir> resumes an interrupted render: frames already there are kept
        frames_dir = Path(os.environ.get("WA_FRAMES") or tempfile.mkdtemp(prefix="wa-frames-"))
        frames_dir.mkdir(parents=True, exist_ok=True)
        n = int(DUR * FPS)
        frame_jobs = [pool.submit(render, demo_frame(i / FPS), frames_dir / f"f{i:04d}.png", DEMO_W, DEMO_H, 1.0)
                      for i in range(n) if not (frames_dir / f"f{i:04d}.png").exists()]
        jobs += frame_jobs

    for j in jobs:
        j.result()
    pool.shutdown()

    if want("icon"):
        make_icns(OUT / "icon/app-icon-dark.png", OUT / "icon/WorkAgent.icns")
        for sz in (512, 256, 128, 64, 32, 16):
            Image.open(OUT / "icon/app-icon-dark.png").resize((sz, sz), Image.LANCZOS).save(OUT / f"icon/app-icon-dark-{sz}.png")

    if frames_dir:
        files = sorted(frames_dir.glob("f*.png"))
        frames = [Image.open(f).convert("RGB") for f in files]
        dur = int(round(1000 / FPS))
        frames[0].save(OUT / "demo.webp", save_all=True, append_images=frames[1:], duration=dur, loop=0, quality=90, method=4)
        # GIF: one shared palette across frames avoids flicker
        sample = Image.new("RGB", (DEMO_W, DEMO_H * 4))
        for k, idx in enumerate((10, len(frames) // 3, len(frames) * 2 // 3, int(TL["done"] * FPS) + 8)):
            sample.paste(frames[min(idx, len(frames) - 1)], (0, DEMO_H * k))
        pal = sample.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
        gif = [f.quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG) for f in frames]
        gif[0].save(OUT / "demo.gif", save_all=True, append_images=gif[1:], duration=dur, loop=0, optimize=False, disposal=1)
        frames[int(sum(TL["think"]) / 2 * FPS)].save(OUT / "demo-still-thinking.png")
        shutil.rmtree(frames_dir)

    print("done ->", OUT)


if __name__ == "__main__":
    main(sys.argv)
