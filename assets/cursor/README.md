# WorkAgent cursor

> This describes **Leaf**, the original design, and its icon files. The app now has five designs you can choose from; they live in `src/workagent/ui/cursors.js` and `cursors.css`.

A smooth, light green pointer with a layered glowing halo, built so you can always tell **the agent's cursor from yours** and **what it is doing**.

| File | Use |
| --- | --- |
| `icon/app-icon-dark.png` (1024) + `-512/-256/-128/-64/-32/-16` | App / Dock icon (main) |
| `icon/app-icon-light.png` | Light variant |
| `icon/WorkAgent.icns` | Drop-in macOS app icon |
| `icon/cursor-1024.png` | The cursor alone, transparent, with halo |
| `pointer/pointer-32.png`, `@2x` · `pointer-48.png`, `@2x` | Real on-screen pointer, no halo (hotspot in `*.hotspot.txt`) |
| `pointer/pointer-glow-64@2x.png` | On-screen pointer with halo (64 pt canvas) |
| `actions-light.png`, `actions-dark.png` | All action states on one sheet |
| `states/*.png` | Each action state, transparent |
| `demo.webp` / `demo.gif` | 50 fps animated demo: move → click → type → hover → click → think → done |
| `playground.html` | Live playground: drive the cursor yourself, trigger every action, tune the physics with sliders (open in a browser; `#demo` autoplays) |

Regenerate everything with `.venv/bin/python assets/cursor/make_cursor.py` (needs Google Chrome). Pass `icon`, `cursor`, `states` or `demo` to build only part of it. The app icon files still show the earlier blue cursor; `icon` (or a full run) replaces them with the green one.

## Why it is easy to follow

- **Visible on anything.** The white rim, thin dark green outline and green glow keep it readable on white, black and busy screens, and it does not blend into the blue of buttons, links and selections.
- **Out of the way.** 40 px long on the real screen.
- **Precise.** The hotspot is the apex of the rounded tip and stays there at every size and during every animation.
- **Never confused with your pointer.** Colour, halo and the name tag mark it as the agent's.
- **Says what it is doing.** Every action has a motion, a glyph and a plain-word tag, so nothing depends on colour alone.

## Actions

Idle (breathing halo) · Pointing (target ring, brighter halo) · Click (spring press + ripple) · Double-click · Right-click · Drag (dashed trail) · Scroll (wheel capsule) · Type (cursor parks, caret) · Thinking (forges into a spinning ball) · Done (deep green tag, check) · Needs you (amber tag).

## Motion spec (as used in the demo)

Everything is simulated at 1 kHz and sampled per frame, so timing does not depend on frame rate.

| What | Model | Values |
| --- | --- | --- |
| Path | Minimum-jerk profile along a gentle arc | Duration from Fitts's law: `0.30 + 0.15·log2(1 + d/36)` s |
| Tip (pivot) | Spring toward the path | 6 Hz, ζ 0.85: lands exactly on target |
| Body swing | Rigid body hinged at the tip. Torque at the centre of mass = r × (−c·v − m·a), plus a restoring spring and damping. Moving right twists it clockwise, so it trails behind its motion | 2.4 Hz, ζ 0.36, drag 0.08 per px/s, inertia 0.008 per px/s²; soft-limited at 38°. Always returns to its resting angle |
| Name tag | Spring toward the cursor, 18 px tether | 7 Hz, ζ 0.55 |
| Click press | Spring, target 0.84× for 75 ms | 9 Hz, ζ 0.38 (small rebound) |
| Ripple | Cubic ease-out from the hotspot | 0.6 s |
| Badge / tag pop | Spring step | 4.2 Hz ζ 0.42 / 5.5 Hz ζ 0.55 |
| Thinking | The arrowhead's 4 corners morph point-for-point into an equal-area ball (4 quarter arcs), which spins with rotating shading, a glowing core swirling inside and a fixed glass highlight, then unfolds | 0.45 s forge and unfold, about 1.7 turns/s; the slow-down is timed to land on a whole turn, so the tip returns to the same hotspot and angle, then a small landing bounce |
| Halo | Breathing + speed + hover + keystroke blip | 1.8 s period; +35% at full speed |
| Motion blur | 6 sub-frame ghosts, strength ∝ speed | 4.5 ms apart |
| Hover | Detected from the cursor's real position | 60 ms smoothing |
