/* The WorkAgent cursors: five designs and the engine that draws and moves them. Used by the overlay on the real
   screen (cursor.js) and by the gallery in the WorkAgent window (app.js).

   A design is one piece of material with three forms: the cursor, a ball (thinking) and the chat bubble. All three
   are outlines of N points in the same order, tip first, so any form flows into any other by moving each point to
   its partner. The tip (hotspot) is at 0,0 in every form: it is also the bubble's top-left corner, so opening and
   closing the chat happens around a point that stays still.

   Outlines are in units of 1/100 of the design's size, y down. */
"use strict";
(() => {
const TAU = Math.PI * 2, RAD = Math.PI / 180;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const lerp = (a, b, u) => a + (b - a) * u;
const smooth = (a, b, v) => { const u = clamp((v - a) / (b - a), 0, 1); return u * u * (3 - 2 * u); };
const ease = (t) => (t = clamp(t, 0, 1), t < .5 ? 4 * t ** 3 : 1 - ((-2 * t + 2) ** 3) / 2);
const minJerk = (u) => (u = clamp(u, 0, 1), u ** 3 * (10 - 15 * u + 6 * u * u));
function springStep(dt, f, z) {
  if (dt <= 0) return 0;
  const w = TAU * f, wd = w * Math.sqrt(1 - z * z);
  return 1 - Math.exp(-z * w * dt) * (Math.cos(wd * dt) + z * w / wd * Math.sin(wd * dt));
}
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;

/* ------------------------------------------------------------------ outlines
   Four quarters, each from the middle of one corner to the middle of the next: half a corner, an edge, half a corner. */
const CORNER = 12, EDGE = 16, QUARTER = 2 * CORNER + EDGE, N = 4 * QUARTER;

function fromCorners(corners) {  // corners[k](u) → point, u from 0 (arriving) to 1 (leaving)
  const pts = [];
  for (let k = 0; k < 4; k++) {
    const a = corners[k], b = corners[(k + 1) % 4], p = a(1), q = b(0);
    for (let j = 0; j < CORNER; j++) pts.push(a(.5 + .5 * j / (CORNER - 1)));
    for (let j = 1; j <= EDGE; j++) pts.push([lerp(p[0], q[0], j / (EDGE + 1)), lerp(p[1], q[1], j / (EDGE + 1))]);
    for (let j = 0; j < CORNER; j++) pts.push(b(.5 * j / CORNER));
  }
  return pts;
}

const bezier = (a, b, c, d) => (u) => {
  const v = 1 - u, i = v * v * v, j = 3 * v * v * u, k = 3 * v * u * u, l = u * u * u;
  return [i * a[0] + j * b[0] + k * c[0] + l * d[0], i * a[1] + j * b[1] + k * c[1] + l * d[1]];
};

/* A four-cornered shape with rounded corners, moved so that the apex of the first corner is at 0,0. */
function roundedQuad(V, R, K = .6) {
  const corners = V.map((p, i) => {
    const q = V[(i + 3) % 4], r = V[(i + 1) % 4];
    const nu = Math.hypot(q[0] - p[0], q[1] - p[1]), nw = Math.hypot(r[0] - p[0], r[1] - p[1]);
    const u = [(q[0] - p[0]) / nu, (q[1] - p[1]) / nu], w = [(r[0] - p[0]) / nw, (r[1] - p[1]) / nw];
    const th = Math.acos(clamp(u[0] * w[0] + u[1] * w[1], -1, 1)), d = Math.min(R[i] / Math.tan(th / 2), .45 * nu, .45 * nw);
    const a = [p[0] + u[0] * d, p[1] + u[1] * d], b = [p[0] + w[0] * d, p[1] + w[1] * d];
    return bezier(a, [lerp(a[0], p[0], K), lerp(a[1], p[1], K)], [lerp(b[0], p[0], K), lerp(b[1], p[1], K)], b);
  });
  const [ax, ay] = corners[0](.5);
  return fromCorners(corners).map(([x, y]) => [x - ax, y - ay]);
}

/* Any other outline, as four polylines that meet at the points which become the bubble's corners. Every vertex is
   kept (sharp corners stay sharp); the points left over fill the longest gaps. */
function fromPolylines(quarters) {
  return quarters.flatMap((line) => {
    const len = [0];
    for (let i = 1; i < line.length; i++) len.push(len[i - 1] + Math.hypot(line[i][0] - line[i - 1][0], line[i][1] - line[i - 1][1]));
    const total = len[len.length - 1];
    let at = len;
    if (line.length > QUARTER) at = Array.from({ length: QUARTER + 1 }, (_, i) => total * i / QUARTER);
    else {
      const gaps = len.slice(1).map((b, i) => ({ a: len[i], b, n: 1 }));
      for (let spare = QUARTER - gaps.length; spare > 0; spare--) gaps.reduce((m, g) => (g.b - g.a) / g.n > (m.b - m.a) / m.n ? g : m).n++;
      at = gaps.flatMap((g) => Array.from({ length: g.n }, (_, i) => lerp(g.a, g.b, i / g.n))).concat(total);
    }
    let i = 1;
    return at.slice(0, QUARTER).map((d) => {
      while (i < line.length - 1 && len[i] < d - 1e-9) i++;
      const u = len[i] > len[i - 1] ? clamp((d - len[i - 1]) / (len[i] - len[i - 1]), 0, 1) : 0;
      return [lerp(line[i - 1][0], line[i][0], u), lerp(line[i - 1][1], line[i][1], u)];
    });
  });
}

const turn = (pts, deg) => { const c = Math.cos(deg * RAD), s = Math.sin(deg * RAD); return pts.map(([x, y]) => [x * c - y * s, x * s + y * c]); };

/* The bubble: [0,0]–[w,h]; corners are { r } rounded or { cut } chamfered, clockwise from the top left. */
function bubble(w, h, corners) {
  const lim = Math.min(w, h) / 2, P = [[0, 0], [w, 0], [w, h], [0, h]], along = [[0, -1], [1, 0], [0, 1], [-1, 0]];
  const R = corners.map((c) => Math.min(c.cut ?? c.r, lim));
  const turns = P.map((p, k) => {
    const r = R[k], d = along[k], e = along[(k + 1) % 4], a = [p[0] - d[0] * r, p[1] - d[1] * r], b = [p[0] + e[0] * r, p[1] + e[1] * r];
    if (corners[k].cut) return (u) => [lerp(a[0], b[0], u), lerp(a[1], b[1], u)];
    const o = [a[0] + e[0] * r, a[1] + e[1] * r];
    return (u) => { const f = u * TAU / 4, c = r * Math.cos(f), s = r * Math.sin(f); return [o[0] - e[0] * c + d[0] * s, o[1] - e[1] * c + d[1] * s]; };
  });
  const pts = fromCorners(turns);
  // A round right end is mostly corners. Its points are spread evenly, or the outline kinks where they bunch up.
  const a = R[1] * TAU / 8, b = R[2] * TAU / 8, edge = h - R[1] - R[2];
  if (!corners[1].cut && a + b > edge) {
    for (let j = 0; j < QUARTER; j++) {
      const d = j / QUARTER * (a + edge + b);
      pts[QUARTER + j] = d < a ? turns[1](.5 + .5 * d / a) : d < a + edge ? [w, R[1] + d - a] : turns[2](.5 * (d - a - edge) / b);
    }
  }
  return pts;
}

function centre(pts) {  // area and centre of mass
  let A = 0, X = 0, Y = 0;
  pts.forEach((p, i) => { const q = pts[(i + 1) % pts.length], c = p[0] * q[1] - q[0] * p[1]; A += c; X += (p[0] + q[0]) * c; Y += (p[1] + q[1]) * c; });
  return { area: Math.abs(A / 2), x: X / (3 * A), y: Y / (3 * A) };
}

const smoothPath = (pts) => "M" + pts.map((p) => p[0].toFixed(2) + " " + p[1].toFixed(2)).join("L") + "Z";

/* The same outline in square pixels: fill the cells whose centre is inside, then walk around their edge. */
function pixelPath(pts, cell) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [x, y] of pts) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
  const cx = Math.floor(x0 / cell) - 1, cy = Math.floor(y0 / cell) - 1, W = Math.ceil(x1 / cell) - cx + 2, H = Math.ceil(y1 / cell) - cy + 2;
  const on = new Uint8Array(W * H);
  for (let r = 0; r < H; r++) {
    const y = (cy + r + .5) * cell, hits = [];
    for (let i = 0; i < pts.length; i++) {
      const p = pts[i], q = pts[(i + 1) % pts.length];
      if (p[1] <= y !== q[1] <= y) hits.push([p[0] + (y - p[1]) / (q[1] - p[1]) * (q[0] - p[0]), q[1] > p[1] ? 1 : -1]);
    }
    hits.sort((a, b) => a[0] - b[0]);
    for (let i = 0, w = 0; i < hits.length - 1; i++) {
      w += hits[i][1];
      if (!w) continue;
      const a = Math.max(0, Math.ceil(hits[i][0] / cell - .5) - cx), b = Math.min(W - 1, Math.ceil(hits[i + 1][0] / cell - .5) - 1 - cx);
      for (let c = a; c <= b; c++) on[r * W + c] = 1;
    }
  }
  const V = W + 1, next = new Map();
  const edge = (a, b) => { const l = next.get(a); if (l) l.push(b); else next.set(a, [b]); };
  for (let r = 1; r < H - 1; r++) for (let c = 1; c < W - 1; c++) {
    if (!on[r * W + c]) continue;
    const a = r * V + c;
    if (!on[(r - 1) * W + c]) edge(a, a + 1);
    if (!on[r * W + c + 1]) edge(a + 1, a + 1 + V);
    if (!on[(r + 1) * W + c]) edge(a + 1 + V, a + V);
    if (!on[r * W + c - 1]) edge(a + V, a);
  }
  let d = "";
  for (const [start, l] of next) {
    while (l.length) {
      let at = start, dir = 0, path = "";
      do {
        const to = next.get(at).pop(), nd = to - at;
        if (nd !== dir) { path += (path ? "L" : "M") + (at % V + cx) * cell + " " + (Math.floor(at / V) + cy) * cell; dir = nd; }
        at = to;
      } while (at !== start);
      d += path + "Z";
    }
  }
  return d || "M0 0";
}

/* ------------------------------------------------------------------ the five designs */
const stops = (list) => list.map(([o, c, a = 1]) => `<stop offset="${o}" stop-color="${c}" stop-opacity="${a}"/>`).join("");

const LEAF = (() => {
  const h = 27 * RAD, V = [[0, 0], [100 * Math.cos(h), -100 * Math.sin(h)], [76, 0], [100 * Math.cos(h), 100 * Math.sin(h)]];
  return turn(roundedQuad(V, [7, 19, 22, 19]), 58);
})();

const EMBER = (() => {
  const line = (f, n = 60) => Array.from({ length: n + 1 }, (_, i) => f(i / n));
  const side = bezier([0, 0], [25, -3], [36, -37], [66, -37]), cap = bezier([66, -37], [88, -37], [103, -20], [103, 0]);
  const flip = ([x, y]) => [x, -y];
  return turn(fromPolylines([line(side), line(cap), line(cap).reverse().map(flip), line(side).reverse().map(flip)]), 54);
})();

const NEON = turn(roundedQuad([[0, 0], [104, -45], [50, 0], [104, 45]], [1.5, 3, 4, 3]), 57);

const PLANE = { nose: [0, 0], w1: [104, -50], r1: [81, -7], keel: [100, 9], r2: [73, 13], w2: [92, 43] };
const PLANE_TURN = 56;
const AIRMAIL = (() => {
  const p = PLANE;
  return turn(fromPolylines([[p.nose, p.w1], [p.w1, p.r1, p.keel], [p.keel, p.r2, p.w2], [p.w2, p.nose]]), PLANE_TURN);
})();

const BITS = `
  #.........
  ##........
  ###.......
  ####......
  #####.....
  ######....
  #######...
  ########..
  #########.
  ##########
  ######....
  ###.###...
  ##..###...
  #....###..
  .....###..`.trim().split("\n").map((r) => r.trim());
const CELL = 100 / 16;
const ARCADE = (() => {
  const on = (r, c) => BITS[r]?.[c] === "#", next = new Map();
  BITS.forEach((row, r) => [...row].forEach((_, c) => {
    if (!on(r, c)) return;
    if (!on(r - 1, c)) next.set(`${c},${r}`, [c + 1, r]);
    if (!on(r, c + 1)) next.set(`${c + 1},${r}`, [c + 1, r + 1]);
    if (!on(r + 1, c)) next.set(`${c + 1},${r + 1}`, [c, r + 1]);
    if (!on(r, c - 1)) next.set(`${c},${r + 1}`, [c, r]);
  }));
  const loop = [[0, 0]];
  for (let p = next.get("0,0"); p[0] || p[1]; p = next.get(String(p))) loop.push(p);
  loop.push([0, 0]);
  const at = (x, y) => loop.findIndex((p) => p[0] === x && p[1] === y), a = at(10, 10), b = at(8, 15), c = at(0, 14);
  const corners = (q) => q.filter((p, i) => !i || i === q.length - 1 || (q[i - 1][0] !== q[i + 1][0] && q[i - 1][1] !== q[i + 1][1]));
  return fromPolylines([loop.slice(0, a + 1), loop.slice(a, b + 1), loop.slice(b, c + 1), loop.slice(c)]
    .map((q) => corners(q).map(([x, y]) => [x * CELL, y * CELL])));
})();

const DESIGNS = [
  {
    id: "leaf", name: "Leaf", about: "Soft, light and easy to spot. The original.",
    size: 40, outline: LEAF, axis: 58, ball: { x: 55, y: 0, r: 33 }, badge: [74, 26],
    bubble: { h: 50, corners: [{ r: 7 }, { r: 23 }, { r: 23 }, { r: 23 }] },
    line: { color: "#0f5a2e", opacity: .6, w: 1, chat: 1 }, rim: { color: "#fff", opacity: .95, w: .88, chat: 1.75 },
    fill: { from: [.15, 0], to: [.85, 1], stops: [[0, "#dcffdc"], [.42, "#90ee90"], [1, "#46c86a"]] }, sheen: .55, veil: "#c4f7c8", edge: "#0b5a2c",
    halo: [["#90ee90", 10.4, 8, .39], ["#6fe48a", 4.8, 3.2, .72], ["#dcffdc", 1.6, 1.04, 1]], aura: ["#6fe48a", .45],
    glow: ["#dcffdc", "#6fe48a", "#90ee90"], swirl: ["#fff", "#0b5a2c"], core: "#f6fff6", ghost: "#90ee90",
  },
  {
    id: "ember", name: "Ember", about: "A drop of fire. It sways more than the others.",
    size: 42, outline: EMBER, axis: 54, badge: [80, 34],
    bubble: { h: 52, corners: [{ r: 3 }, { r: 26 }, { r: 26 }, { r: 26 }] },
    line: { color: "#7a1f04", opacity: .6, w: 1, chat: 1 }, rim: { color: "#fff4e0", opacity: .95, w: .9, chat: 1.75 },
    fill: { from: [.05, 0], to: [.9, 1], stops: [[0, "#ffd98a"], [.4, "#ffa24a"], [1, "#ff6a33"]] }, sheen: .4, veil: "#ffd29a", edge: "#8f2503",
    halo: [["#ff8a3c", 11, 9, .42], ["#ff7a2e", 5, 3.6, .7], ["#ffe7b8", 1.6, 1.1, 1]], aura: ["#ff8a3c", .45],
    glow: ["#fff0c9", "#ff9a45", "#ff8a3c"], swirl: ["#fff3c4", "#a82a02"], core: "#fffbe6", ghost: "#ff9a4a",
    detail: (s, u) => {
      const [x, y] = turn([[68, 0]], 54)[0];
      return { defs: `<radialGradient id="${u}hot"><stop offset="0" stop-color="#fffbe0"/><stop offset=".55" stop-color="#ffe58a" stop-opacity=".85"/><stop offset="1" stop-color="#ffc857" stop-opacity="0"/></radialGradient>`,
        svg: `<g data-flicker="${x * s} ${y * s}"><ellipse cx="${x * s}" cy="${y * s}" rx="${27 * s}" ry="${19 * s}" transform="rotate(54 ${x * s} ${y * s})" fill="url(#${u}hot)"/></g>` };
    },
    phys: { swHz: 1.9, swZ: .3, drag: .11, maxDeg: 46 },
  },
  {
    id: "neon", name: "Neon", about: "Dark glass with a lit edge. Quick and stiff.",
    size: 44, outline: NEON, axis: 57, ball: { x: 58, y: 0, r: 31 }, badge: [84, 22],
    bubble: { h: 50, corners: [{ r: 1 }, { cut: 13 }, { r: 2 }, { cut: 13 }] },
    line: { color: "#090a1c", opacity: .55, w: 1.1, chat: 1 }, rim: { gradient: [[0, "#5ff4ff"], [.5, "#8aa2ff"], [1, "#ff5fd2"]], opacity: 1, w: 1.7, chat: 1.8 },
    fill: { from: [0, 0], to: [1, 1], stops: [[0, "#1c2350"], [1, "#160f33"]] }, sheen: .1, edge: "#7fe9ff",
    halo: [["#ff4fcb", 9, 9, .34], ["#58c8ff", 4.5, 3.6, .62], ["#a6f6ff", 1.4, 1.1, .7]], aura: ["#6d8dff", .32],
    glow: ["#a6f6ff", "#6d8dff", "#ff4fcb"], swirl: ["#5ff4ff", "#ff4fcb"], core: "#e9fdff", ghost: "#6fd6ff",
    phys: { swHz: 3.4, swZ: .5, drag: .055, maxDeg: 26 },
  },
  {
    id: "airmail", name: "Airmail", about: "A paper plane. It crumples up while it thinks.",
    size: 46, outline: AIRMAIL, axis: PLANE_TURN, badge: [84, 26], ballFx: "paper",
    bubble: { h: 54, corners: [{ r: 1 }, { r: 3 }, { r: 3 }, { r: 3 }] },
    line: { color: "#24406f", opacity: .9, w: 1.1, chat: 1 }, rim: { color: "#fff", opacity: 1, w: .6, chat: .6 },
    fill: { from: [0, 0], to: [.6, 1], stops: [[0, "#ffffff"], [1, "#eef3fb"]] }, sheen: 0, edge: "#24406f",
    halo: [["#7db3ff", 7, 8, .34]], aura: ["#8fbcff", .3], shadow: { x: 2.5, y: 5, blur: 4, color: "#14294f", opacity: .34 },
    glow: ["#ffffff", "#a9ccff", "#8fbcff"], ghost: "#b9d3fb", stripes: ["#d8344a", "#2f62b8"],
    detail: (s, u) => {
      const at = (...k) => turn(k.map((n) => PLANE[n]), PLANE_TURN).map((p) => p.map((v) => (v * s).toFixed(2)).join(" ")).join("L");
      return { defs: `<linearGradient id="${u}w2" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#eaf1fd"/><stop offset="1" stop-color="#bfd3f3"/></linearGradient>`,
        svg: `<path d="M${at("nose", "r2", "w2")}Z" fill="url(#${u}w2)"/><path d="M${at("nose", "r1", "keel")}Z" fill="#7fa3dc"/><path d="M${at("nose", "keel", "r2")}Z" fill="#557fc4"/>
          <path d="M${at("w1", "nose", "r1")}M${at("nose", "keel")}M${at("nose", "r2")}" fill="none" stroke="#24406f" stroke-opacity=".5" stroke-width=".7" stroke-linejoin="round"/>` };
    },
    phys: { swHz: 1.7, swZ: .42, drag: .09, maxDeg: 34 },
  },
  {
    id: "arcade", name: "Arcade", about: "Big square pixels, from arrow to chat and back.",
    size: 40, outline: ARCADE, axis: 58, ball: { x: 50, y: 0, r: 36 }, badge: [82, 26], cell: CELL, ballFx: "pixel",
    bubble: { h: 50, corners: [{ r: 0 }, { r: 9 }, { r: 9 }, { r: 9 }] },
    line: { color: "#1d1430", opacity: 1, w: 2.5, chat: 2.5 }, rim: null,
    fill: { from: [0, 0], to: [0, 1], stops: [[0, "#fff3a6"], [.13, "#fff3a6"], [.13, "#ffd42e"], [.8, "#ffd42e"], [.8, "#f0a412"], [1, "#f0a412"]] }, sheen: 0, edge: null, bands: [5, 7.5],
    halo: [], aura: null, shadow: { x: 5, y: 5, blur: 0, color: "#1d1430", opacity: .3 }, glow: null, ghost: "#ffd42e",
    phys: { gain: 0, drag: 0 },
  },
];

/* The crumpled paper ball, in units of its radius: corner points, then [corners of each crease, its shade]. */
const CREASE_AT = [[-.28, -.2], [.3, -.34], [.42, .24], [-.12, .44], [-1.25, -.35], [-.5, -1.2], [.45, -1.25], [1.25, -.3], [1.1, .75], [.2, 1.3], [-.85, 1.05]];
const CREASES = [[[0, 1, 2], "#ffffff"], [[0, 2, 3], "#c9d9f3"], [[0, 4, 5], "#e9f0fc"], [[0, 5, 6], "#b4c9ec"], [[0, 6, 1], "#f6f9ff"], [[1, 6, 7], "#d3e0f6"],
  [[1, 7, 2], "#a7bfe7"], [[2, 7, 8], "#f1f6ff"], [[2, 8, 9], "#8fade0"], [[2, 9, 3], "#dde8f9"], [[3, 9, 10], "#ffffff"], [[3, 10, 0], "#a7bfe7"], [[0, 10, 4], "#d3e0f6"]];

/* Its edge: a polygon with uneven corners instead of a circle. → distance from the centre in direction a */
const DENTS = [1.07, .95, 1.1, .98, 1.04, .93, 1.09, .97, 1.05, .94];
function dent(a) {
  const n = DENTS.length, step = TAU / n, u = ((a % TAU) + TAU) % TAU, i = Math.floor(u / step), p = DENTS[i % n], q = DENTS[(i + 1) % n], f = u - i * step;
  return p * q * Math.sin(step) / (p * Math.sin(f) + q * Math.sin(step - f));
}

/* ------------------------------------------------------------------ words and glyphs on the name tag */
const GLYPH = {
  agent: '<path d="M8 1.2 9.5 6.5 14.8 8 9.5 9.5 8 14.8 6.5 9.5 1.2 8 6.5 6.5Z" fill="currentColor" stroke="none"/>',
  moving: '<path d="M2.5 8h10M8.8 4.2 12.6 8l-3.8 3.8"/>',
  pointing: '<circle cx="8" cy="8" r="5.6"/><circle cx="8" cy="8" r="1.6" fill="currentColor" stroke="none"/>',
  click: '<circle cx="8" cy="8" r="2.4" fill="currentColor" stroke="none"/><path d="M8 1.6v2.1M8 12.3v2.1M1.6 8h2.1M12.3 8h2.1M3.5 3.5l1.4 1.4M11.1 11.1l1.4 1.4M12.5 3.5l-1.4 1.4M4.9 11.1l-1.4 1.4"/>',
  double: '<circle cx="8" cy="8" r="2.2" fill="currentColor" stroke="none"/><circle cx="8" cy="8" r="4.6"/><circle cx="8" cy="8" r="6.8" stroke-opacity=".55"/>',
  right: '<path d="M3 4.3h10M3 8h10M3 11.7h6"/>',
  scroll: '<path d="M4.6 6.2 8 2.8l3.4 3.4M4.6 9.8 8 13.2l3.4-3.4"/>',
  typing: '<rect x="1.5" y="4" width="13" height="8.2" rx="2"/><path d="M4.4 6.9h.01M6.8 6.9h.01M9.2 6.9h.01M11.6 6.9h.01M5.4 9.7h5.2"/>',
  thinking: '<circle cx="3.6" cy="8" r="1.5" fill="currentColor" stroke="none"/><circle cx="8" cy="8" r="1.5" fill="currentColor" stroke="none"/><circle cx="12.4" cy="8" r="1.5" fill="currentColor" stroke="none"/>',
  done: '<path d="M3.2 8.4 6.6 11.6 12.9 4.6"/>',
  needs: '<path d="M8 2.8v6.4" stroke-width="2.2"/><circle cx="8" cy="12.6" r="1.3" fill="currentColor" stroke="none"/>',
};
const LABEL = { agent: "Agent", moving: "Moving", pointing: "Pointing", click: "Clicking", double: "Double-clicking", right: "Right-clicking",
  scroll: "Scrolling", typing: "Typing", thinking: "Thinking", done: "Done", needs: "Needs you" };

/* ------------------------------------------------------------------ the engine */
const PHYS = { tipHz: 9, tipZ: .85, swHz: 2.4, swZ: .36, gain: .008, drag: .08, maxDeg: 38, tagHz: 7, tether: 18 };
const FORGE = .45, SPIN = TAU * 1.65;  // cursor ⇄ ball
const BLOB = 46;                       // the bubble folds to about this size before it takes the cursor's shape
const FOLD = .4;                       // how long the bubble takes to be drawn back towards its tip
const BEAT = .7;                       // the finished cursor is shown this long before it starts to think
// The corner opposite the tip becomes the notch. It moves last, so the outline stays round until the notch is pressed in.
const LATE = Array.from({ length: N }, (_, i) => .5 + .5 * Math.cos(clamp((i - 2 * QUARTER) / (.9 * QUARTER), -1, 1) * Math.PI));
let serial = 0;

class Cursor {
  /* opts: design, scale (1 = real size), width of the bubble, clock (seconds; tests pass their own), onSubmit, onCancel, onResize,
     demo (no typing: the gallery) */
  constructor(root, opts = {}) {
    this.opts = opts;
    this.root = root;
    this.clock = opts.clock || (() => performance.now() / 1000);
    this.uid = `wac${++serial}-`;
    root.classList.add("wac");
    root.classList.toggle("demo", !!opts.demo);
    root.innerHTML = `<div class="wac-ring"></div>
      <div class="wac-caps"><svg class="u" width="12" height="8.5" viewBox="0 0 14 10"><path d="M2 8l5-5 5 5"/></svg><b></b><svg class="d" width="12" height="8.5" viewBox="0 0 14 10"><path d="M2 2l5 5 5-5"/></svg></div>
      ${'<div class="wac-ghost"></div>'.repeat(4)}
      <div class="wac-cur"><div class="wac-halo"></div><div class="wac-body"></div><div class="wac-badge"></div>
        <div class="wac-chat"><textarea rows="1" placeholder="What should I do?" aria-label="What should WorkAgent do?" spellcheck="false" autocomplete="off"></textarea><button type="button" class="wac-send" aria-label="Start" title="Start (Return)"><svg viewBox="0 0 16 16"><path d="M13 3.2v4.1a2 2 0 0 1-2 2H3.4M6.4 6.1 3.2 9.3l3.2 3.2"/></svg></button></div></div>
      <div class="wac-tag"><svg viewBox="0 0 16 16"></svg><span></span></div>`;
    const q = (c) => root.querySelector(".wac-" + c);
    this.el = { ring: q("ring"), caps: q("caps"), ghosts: [...root.querySelectorAll(".wac-ghost")], cur: q("cur"), halo: q("halo"), body: q("body"),
      badge: q("badge"), chat: q("chat"), input: root.querySelector("textarea"), send: q("send"), tag: q("tag") };
    this.S = { x: 0, y: 0, vx: 0, vy: 0, th: 0, thv: 0, tx: 0, ty: 0, tvx: 0, tvy: 0, p: 1, pv: 0, hv: 0 };
    this.F = { phase: "idle", t0: 0, psi: 0, psiU: 0, landAt: -9 };
    this.C = { on: false, openAt: 0, closedAt: -9, landed: -9, w0: 0, h0: 0, folding: false, W: opts.width || 440, H: 50, w: BLOB, wv: 0, h: BLOB, hv: 0, b: 0, bv: 0 };
    this.fly = null; this.hold = [0, 0]; this.bend = 1; this.pointAt = Infinity; this.unpointAt = Infinity; this.pointing = false;
    this.pressUntil = 0; this.pressAgain = Infinity;
    this.act = ""; this.actUntil = 0; this.manual = ""; this.note = ""; this.shown = ""; this.shownAt = 0; this.badgeAt = 0; this.keyAt = -9; this.dir = 1; this.flashAt = -9;
    this.vis = { on: false, at: -9 };
    this.trail = [];
    this.last = this.clock();
    this.setDesign(opts.design);
    this._listen();
  }

  /* ---------------------------------------------------------------- drawing */
  setDesign(id) {
    const D = this.D = DESIGNS.find((d) => d.id === id) || DESIGNS[0], u = this.uid, k = this.opts.scale || 1;
    this.P = { ...PHYS, ...D.phys };
    if (reduced) this.P.gain = this.P.drag = 0;
    this.root.dataset.cursor = D.id;
    this.size = D.size * k;
    const s = this.s = this.size / 100;
    this.cell = D.cell ? D.cell * s : 0;
    this.shape = D.outline.map(([x, y]) => [x * s, y * s]);
    const c = centre(D.outline);
    let o = [c.x, c.y], r = Math.max(28, Math.sqrt(c.area / Math.PI));
    if (D.ball) { [o] = turn([[D.ball.x, D.ball.y]], D.axis); r = D.ball.r; }
    this.O = [o[0] * s, o[1] * s]; this.R = r * s;
    this.ball = fromCorners([0, 1, 2, 3].map((i) => (v) => { const a = (135 + 90 * (i + v) + D.axis) * RAD; return [Math.cos(a), Math.sin(a)]; }));
    if (D.ballFx === "paper") this.ball = this.ball.map(([x, y]) => { const k = dent(Math.atan2(y, x)); return [x * k, y * k]; });
    this.C.H = this.C.h = this.C.base = D.bubble.h;
    this.d0 = this._path(this.shape);
    this.tall = Math.max(...this.shape.map((p) => p[1]));
    this.tagAt = Math.max(...this.shape.map((p) => p[1])) - (this.cell ? -6 : 1);

    const xs = this.shape.map((p) => p[0]), ys = this.shape.map((p) => p[1]), M = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys));
    const mid = [(Math.max(...xs) + Math.min(...xs)) / 2, (Math.max(...ys) + Math.min(...ys)) / 2];
    const join = D.cell ? "miter" : "round", path = (cls, attrs) => `<path class="${cls}" ${attrs} stroke-linejoin="${join}"/>`;
    const paint = (spec, id) => spec.gradient ? `url(#${u}${id})` : spec.color;
    this.el.halo.innerHTML = `<svg><defs>
        ${D.aura ? `<radialGradient id="${u}aura">${stops([[0, D.aura[0], D.aura[1]], [.55, D.aura[0], D.aura[1] * .27], [1, D.aura[0], 0]])}</radialGradient>` : ""}
        ${D.glow ? `<radialGradient id="${u}glow">${stops([[0, D.glow[0], .95], [.38, D.glow[1], .55], [.7, D.glow[2], .16], [1, D.glow[2], 0]])}</radialGradient>` : ""}</defs>
        ${D.aura ? `<circle class="aura" cx="${mid[0]}" cy="${mid[1]}" r="${1.25 * M}" fill="url(#${u}aura)"/>` : ""}
        ${D.glow ? `<circle class="glow" r="1" fill="url(#${u}glow)" opacity="0"/>` : ""}</svg>` +
      D.halo.map(([color, w, blur, a]) => `<svg style="filter:blur(${blur * k}px)" data-a="${a}">${path("form", `fill="${color}" stroke="${color}" stroke-width="${w * k}"`)}</svg>`).join("");
    const det = D.detail ? D.detail(s, u) : { defs: "", svg: "" }, f = D.fill, sh = D.shadow;
    this.el.body.innerHTML = (sh ? `<svg class="shadow" style="${sh.blur ? `filter:blur(${sh.blur * k}px);` : ""}opacity:${sh.opacity}">${path("form", `fill="${sh.color}" transform="translate(${sh.x * k} ${sh.y * k})"${D.cell ? ` stroke="${sh.color}" stroke-width="${2 * D.line.w * k}"` : ""}`)}</svg>` : "") +
      `<svg><defs>
        <linearGradient id="${u}fill" x1="${f.from[0]}" y1="${f.from[1]}" x2="${f.to[0]}" y2="${f.to[1]}">${stops(f.stops)}</linearGradient>
        <linearGradient id="${u}sheen" x1="0" y1="0" x2="0" y2="1">${stops([[0, "#fff", D.sheen], [.45, "#fff", 0]])}</linearGradient>
        ${D.rim?.gradient ? `<linearGradient id="${u}rim" x1="0" y1="0" x2="1" y2="1">${stops(D.rim.gradient)}</linearGradient>` : ""}
        ${D.swirl ? `<linearGradient id="${u}swirl" gradientUnits="userSpaceOnUse">${stops([[0, D.swirl[0], .55], [.4, D.swirl[0], 0], [.6, D.swirl[1], 0], [1, D.swirl[1], .5]])}</linearGradient>
          <radialGradient id="${u}core">${stops([[0, D.core], [.5, D.core, .6], [1, D.core, 0]])}</radialGradient>
          <radialGradient id="${u}spec">${stops([[0, "#fff", .95], [1, "#fff", 0]])}</radialGradient>` : ""}
        ${D.stripes ? `<pattern id="${u}air" width="22" height="22" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="22" x="2" fill="${D.stripes[0]}"/><rect width="6" height="22" x="13" fill="${D.stripes[1]}"/></pattern>` : ""}
        <clipPath id="${u}clip"><path class="form"/></clipPath>${det.defs}</defs>
        ${path("form line", `fill="none" stroke="${D.line.color}" stroke-opacity="${D.line.opacity}"`)}
        ${D.rim ? path("form rim", `fill="none" stroke="${paint(D.rim, "rim")}" stroke-opacity="${D.rim.opacity}"`) : ""}
        ${path("form", `fill="url(#${u}fill)"`)}
        ${D.veil ? `<path class="form veil" fill="${D.veil}" opacity="0"/>` : ""}
        ${D.sheen ? `<path class="form sheen" fill="url(#${u}sheen)"/>` : ""}
        <g class="detail" clip-path="url(#${u}clip)">${det.svg}</g>
        ${D.stripes ? `<g class="stripes" clip-path="url(#${u}clip)" opacity="0"><path class="form" fill="none" stroke="url(#${u}air)" stroke-width="9"/></g>` : ""}
        <g class="ballfx" clip-path="url(#${u}clip)" opacity="0">${this._ballSvg(D, u)}</g>
        ${D.edge ? path("form", `fill="none" stroke="${D.edge}" stroke-opacity=".25" stroke-width="${.36 * k}"`) : ""}</svg>`;
    for (const g of this.el.ghosts) g.innerHTML = `<svg><path d="${this.d0}" fill="${D.ghost}"/></svg>`;
    const body = this.el.body, halo = this.el.halo, one = (r, c) => r.querySelector(c);
    this.G = { forms: [...halo.querySelectorAll(".form"), ...body.querySelectorAll(".form")], halos: [...halo.querySelectorAll("svg[data-a]")],
      aura: one(halo, ".aura"), glow: one(halo, ".glow"), line: one(body, ".line"), rim: one(body, ".rim"), sheen: one(body, ".sheen"), veil: one(body, ".veil"), detail: one(body, ".detail"),
      flicker: one(body, "[data-flicker]"), stripes: one(body, ".stripes"), ballfx: one(body, ".ballfx"), stops: body.querySelectorAll(`#${u}fill stop`), swirl: one(body, `#${u}swirl`),
      cores: [...body.querySelectorAll(".core")], spec: one(body, ".spec"), facets: [...body.querySelectorAll(".facet")], svgs: [...this.root.querySelectorAll(".wac-halo svg, .wac-body svg, .wac-ghost svg")] };
    this.k = k;
    this.rr = .26 * this.size;
    this.el.ring.style.width = this.el.ring.style.height = 2 * this.rr + "px";
    this.bd = Math.max(16, 12 * k);
    const [bx, by] = D.badge;
    this.el.badge.style.cssText = `left:${bx * s - this.bd / 2}px;top:${by * s - this.bd / 2}px;width:${this.bd}px;height:${this.bd}px`;
    this._badge("");
    this.shown = ""; this.drawn = "";
    this._stage(this.C.on || this.C.b > .001);
    this._fit();
    this._draw({ m: 0, spin: 0, wob: 0, pulse: 1 }, this.clock());
  }

  _ballSvg(D, u) {
    if (D.ballFx === "pixel") return '<rect class="core" fill="#fffbe0"/><rect class="core" fill="#fffbe0"/><rect class="core" fill="#fff0a0"/>';
    if (D.ballFx === "paper") {
      return CREASES.map(([, c]) => `<path class="facet" fill="${c}" stroke="#24406f" stroke-opacity=".38" stroke-width=".6" stroke-linejoin="round"/>`).join("");
    }
    return `<path class="form" fill="url(#${u}swirl)"/>${`<ellipse class="core" fill="url(#${u}core)"/>`.repeat(3)}<ellipse class="spec" fill="url(#${u}spec)"/>`;
  }

  /* The drawing area: small around the cursor, wide enough for the bubble while the chat is on screen. */
  _stage(wide) {
    const m = Math.ceil(1.6 * this.size + 40), w = m + (wide ? this.C.W + 60 : 1.2 * this.size + m), h = m + (wide ? 260 : 1.2 * this.size + m);
    for (const e of this.G.svgs) {
      e.setAttribute("viewBox", `${-m} ${-m} ${w} ${h}`); e.setAttribute("width", w); e.setAttribute("height", h);
      e.style.left = e.style.top = -m + "px";
    }
    this.wide = wide;
  }

  _path(pts) { return this.cell ? pixelPath(pts, this.cell) : smoothPath(pts); }

  _badge(kind) {
    const n = this.bd * .55;
    this.badgeKind = kind;
    this.el.badge.className = "wac-badge " + kind;
    this.el.badge.innerHTML = kind === "done" ? `<svg width="${n}" height="${n}" viewBox="0 0 16 16"><path d="M3.2 8.4 6.6 11.6 12.9 4.6"/></svg>`
      : kind === "needs" ? `<svg width="${n}" height="${n}" viewBox="0 0 16 16"><path d="M8 2.8v6.6"/><circle cx="8" cy="12.8" r="1.6" fill="currentColor" stroke="none"/></svg>` : "";
  }

  /* One frame of the material: m = how much of a ball it is, C.b = how much of a bubble. */
  _draw(fg, t) {
    const { G, C, D, O, R } = this, { m, spin, wob, pulse } = fg, b = C.b;
    const key = m <= 0 && Math.abs(b) < 5e-4 ? "cursor" : m <= 0 && Math.abs(1 - b) < 5e-4 ? `bubble ${C.w.toFixed(1)} ${C.h.toFixed(1)}` : "";
    if (!key || key !== this.drawn) {
      this.drawn = key;
      let pts = this.shape;
      if (m > 0) {
        const c = Math.cos(spin), n = Math.sin(spin);
        pts = pts.map((p, i) => {
          const q = this.ball[i], x = (lerp(p[0] - O[0], q[0] * R * (1 + wob), m)) * pulse, y = (lerp(p[1] - O[1], q[1] * R * (1 - wob), m)) * pulse;
          return [O[0] + x * c - y * n, O[1] + x * n + y * c];
        });
      }
      if (key !== "cursor" && b !== 0) {
        const to = bubble(C.w, C.h, D.bubble.corners);
        const mid = b > 0 && b < 1 ? b * (1 - b) : 0;
        pts = pts.map((p, i) => { const v = b + mid * LATE[i]; return [lerp(p[0], to[i][0], v), lerp(p[1], to[i][1], v)]; });
      }
      const d = this.d = key === "cursor" ? this.d0 : this._path(pts), u = clamp(b, 0, 1), k = this.k;
      for (const p of G.forms) p.setAttribute("d", d);
      const rim = D.rim ? lerp(D.rim.w, D.rim.chat, u) * k : 0;
      G.rim?.setAttribute("stroke-width", 2 * rim);
      G.line.setAttribute("stroke-width", 2 * (rim + lerp(D.line.w, D.line.chat, u) * k));
      if (D.bands) {  // the light and the shaded band keep their thickness when the bubble grows
        const h = lerp(this.tall, C.h, u), a = D.bands[0] * k / h, z = 1 - D.bands[1] * k / h;
        [a, a, z, z].forEach((v, i) => G.stops[i + 1].setAttribute("offset", v.toFixed(4)));
      }
      G.sheen?.setAttribute("opacity", ((1 - .6 * m) * (1 - .35 * u)).toFixed(3));
      G.veil?.setAttribute("opacity", (.55 * u).toFixed(3));
      G.detail.setAttribute("opacity", ((1 - smooth(0, .5, m)) * (1 - smooth(0, .4, b))).toFixed(3));
      G.stripes?.setAttribute("opacity", smooth(.45, 1, b).toFixed(3));
      G.ballfx.setAttribute("opacity", (m ** 1.5).toFixed(3));
      G.halos.forEach((h) => { h.style.opacity = (h.dataset.a * (1 - m)).toFixed(3); });
      G.aura?.setAttribute("opacity", (1 - u).toFixed(3));
      if (G.glow) { G.glow.setAttribute("cx", O[0]); G.glow.setAttribute("cy", O[1]); G.glow.setAttribute("r", (2.5 * R * pulse).toFixed(2)); G.glow.setAttribute("opacity", m.toFixed(3)); }
    }
    if (G.flicker) {
      const v = 1 + .1 * Math.sin(t * 9.1) + .07 * Math.sin(t * 14.7 + 1), [x, y] = G.flicker.dataset.flicker.split(" ");
      G.flicker.setAttribute("transform", `translate(${x} ${y}) scale(${v.toFixed(3)}) translate(${-x} ${-y})`);
    }
    if (m > 0) this._drawBall(spin, R * pulse);
  }

  _drawBall(spin, R) {
    const { G, O: [bx, by], D } = this;
    if (D.ballFx === "pixel") {  // a light with a tail steps around the ball, on the pixel grid
      const c = this.cell, snap = (v) => Math.round(v / c) * c, a = Math.round(spin / (TAU / 12)) * TAU / 12;
      [[0, .55, 2], [.85, .55, 1], [1.5, .55, 1]].forEach(([lag, d, n], i) => {
        const e = G.cores[i];
        e.setAttribute("x", snap(bx + d * R * Math.cos(a - lag) - n * c / 2)); e.setAttribute("y", snap(by + d * R * Math.sin(a - lag) - n * c / 2));
        e.setAttribute("width", n * c); e.setAttribute("height", n * c);
      });
      return;
    }
    if (D.ballFx === "paper") {  // creases: uneven triangles that share corners, turned as a whole
      const c = R * Math.cos(spin), n = R * Math.sin(spin), at = ([x, y]) => `${(bx + x * c - y * n).toFixed(2)} ${(by + x * n + y * c).toFixed(2)}`;
      G.facets.forEach((f, i) => f.setAttribute("d", "M" + CREASES[i][0].map((k) => at(CREASE_AT[k])).join("L") + "Z"));
      return;
    }
    const w = G.swirl;
    w.setAttribute("x1", bx - R); w.setAttribute("x2", bx + R); w.setAttribute("y1", by); w.setAttribute("y2", by);
    w.setAttribute("gradientTransform", `rotate(${(spin / RAD).toFixed(2)} ${bx.toFixed(2)} ${by.toFixed(2)})`);
    [[0, .95], [.45, .55], [.9, .28]].forEach(([lag, a], i) => {
      const c = spin - lag, x = bx + .44 * R * Math.cos(c), y = by + .44 * R * Math.sin(c), e = G.cores[i];
      e.setAttribute("cx", x.toFixed(2)); e.setAttribute("cy", y.toFixed(2)); e.setAttribute("rx", (.42 * R).toFixed(2)); e.setAttribute("ry", (.2 * R).toFixed(2));
      e.setAttribute("transform", `rotate(${(c / RAD + 90).toFixed(1)} ${x.toFixed(2)} ${y.toFixed(2)})`); e.setAttribute("opacity", a);
    });
    const hx = bx - .32 * R, hy = by - .4 * R;
    G.spec.setAttribute("cx", hx); G.spec.setAttribute("cy", hy); G.spec.setAttribute("rx", .34 * R); G.spec.setAttribute("ry", .18 * R);
    G.spec.setAttribute("transform", `rotate(-32 ${hx.toFixed(2)} ${hy.toFixed(2)})`);
  }

  /* ---------------------------------------------------------------- thinking: into a ball, spin, back onto the same hotspot */
  _forge(t, dt, thinking) {
    const F = this.F;
    if (F.phase === "idle" && thinking) { F.phase = "forge"; F.t0 = t; F.psi = 0; }
    if (F.phase === "forge" && t >= F.t0 + FORGE) F.phase = "spin";
    if (F.phase === "spin" && !thinking) {  // leave when slowing down over FORGE ends exactly on a whole turn
      const need = SPIN * FORGE / 2, n = Math.ceil((F.psi + need) / TAU);
      F.phase = "wait"; F.psiU = n * TAU - need; F.tu = t + (F.psiU - F.psi) / SPIN;
    }
    if (F.phase === "wait" && thinking) F.phase = "spin";
    if (F.phase === "wait" && t >= F.tu) { F.phase = "unforge"; F.t0 = F.tu; }
    if (F.phase === "unforge" && thinking) { F.phase = "forge"; F.t0 = t - FORGE * .5; }
    if (F.phase === "unforge" && t >= F.t0 + FORGE) { F.phase = "idle"; F.psi = 0; F.landAt = t; }
    let m = 0;
    if (F.phase === "forge") { const u = (t - F.t0) / FORGE; m = ease(u); F.psi += SPIN * ease(u) * dt; }
    else if (F.phase === "spin" || F.phase === "wait") { m = 1; F.psi += SPIN * dt; }
    else if (F.phase === "unforge") { const s = t - F.t0; m = 1 - ease(s / FORGE); F.psi = F.psiU + SPIN * s - SPIN * s * s / (2 * FORGE); }
    const from = F.phase === "unforge" ? -9 : F.t0;
    const pulse = m > 0 ? 1 + .035 * Math.sin(TAU * (t - F.t0) / .55) * m * m - .07 * Math.sin(Math.PI * clamp((t - from) / .2, 0, 1)) : 1;
    const land = 1 + .07 * Math.sin(Math.PI * clamp((t - F.landAt + .14) / .4, 0, 1));
    return { m, spin: F.psi, wob: .04 * m ** 3, pulse, land };
  }

  /* ---------------------------------------------------------------- physics, in steps of about 1 ms */
  _target(t) {
    const f = this.fly;
    if (!f || t >= f.t0 + f.dur) return this.hold;
    const u = minJerk((t - f.t0) / f.dur), { a, b, bend } = f, dx = b[0] - a[0], dy = b[1] - a[1];
    const cx = (a[0] + b[0]) / 2 - dy * bend, cy = (a[1] + b[1]) / 2 + dx * bend;
    return [(1 - u) ** 2 * a[0] + 2 * (1 - u) * u * cx + u * u * b[0], (1 - u) ** 2 * a[1] + 2 * (1 - u) * u * cy + u * u * b[1]];
  }

  _step(dt, t) {
    const { S, P, C } = this, [gx, gy] = this._target(t);
    const w = TAU * P.tipHz, z = P.tipZ;
    const ax = w * w * (gx - S.x) - 2 * z * w * S.vx, ay = w * w * (gy - S.y) - 2 * z * w * S.vy;
    S.vx += ax * dt; S.vy += ay * dt; S.x += S.vx * dt; S.y += S.vy * dt;
    // Torque at the centre of mass: r × (−c·v − m·a). Moving right turns it clockwise: the body trails.
    const ang = this.D.axis * RAD + S.th, c = Math.cos(ang), n = Math.sin(ang), stiff = 1 - clamp(C.b, 0, 1);
    const ap = 9000 * Math.tanh((c * ay - n * ax) / 9000), vp = 2500 * Math.tanh((c * S.vy - n * S.vx) / 2500), rw = TAU * P.swHz;
    S.thv += (-rw * rw * S.th - 2 * P.swZ * rw * S.thv - (P.gain * ap + P.drag * vp) * stiff) * dt;
    S.th += S.thv * dt;
    const lim = 1.5 * P.maxDeg * RAD;
    if (Math.abs(S.th) > lim) { S.th = Math.sign(S.th) * lim; S.thv *= -.3; }
    // The name tag hangs off the tip on a softer spring, tethered.
    const tw = TAU * P.tagHz, tz = .55;
    S.tvx += (tw * tw * (S.x - S.tx) - 2 * tz * tw * S.tvx) * dt; S.tvy += (tw * tw * (S.y - S.ty) - 2 * tz * tw * S.tvy) * dt;
    S.tx += S.tvx * dt; S.ty += S.tvy * dt;
    const sep = Math.hypot(S.tx - S.x, S.ty - S.y);
    if (sep > P.tether) { S.tx = S.x + (S.tx - S.x) * P.tether / sep; S.ty = S.y + (S.ty - S.y) * P.tether / sep; S.tvx = S.vx; S.tvy = S.vy; }
    // Press: a spring with a small rebound.
    const pw = TAU * 9;
    S.pv += (pw * pw * ((t < this.pressUntil ? .84 : 1) - S.p) - 2 * .38 * pw * S.pv) * dt; S.p += S.pv * dt;
    this._stepChat(dt, t);
  }

  /* Opening: the cursor swells into a blob, then runs out to the right. Closing: the bubble is drawn back towards its
     tip, and as it gets small it takes the cursor's shape with a little overshoot. */
  _stepChat(dt, t) {
    const C = this.C, on = C.on && t >= C.openAt, k = this.k, blob = Math.min(BLOB * k, .5 * C.W);
    if (!on && C.b === 0 && !C.folding) return;
    const spring = (x, v, to, f, z) => { const w = TAU * f, a = w * w * (to - C[x]) - 2 * z * w * C[v]; C[v] += a * dt; C[x] += C[v] * dt; };
    const q = reduced ? 3 : 1;
    if (on) {
      spring("b", "bv", 1, 4.6 * q, 1);
      spring("w", "wv", C.b > .3 ? C.W : blob, 3.1 * q, .84);
      spring("h", "hv", C.H, 4.5 * q, .9);
    } else {
      const small = C.w < blob + .22 * (C.W - blob), u = minJerk((t - C.closedAt) * q / FOLD);
      spring("w", "wv", lerp(C.w0, .8 * blob, u), 9 * q, 1);
      spring("h", "hv", lerp(C.h0, .86 * blob, u), 9 * q, 1);
      if (small && C.folding) { C.folding = false; C.landed = t; this.S.thv += this.P.gain ? 4 : 0; }
      spring("b", "bv", small ? 0 : 1, small ? 2.9 * q : 6, small ? .64 : 1);
      if (small && Math.abs(C.b) < 1e-3 && Math.abs(C.bv) < .02) { C.b = C.bv = C.wv = C.hv = 0; C.w = blob; C.h = C.base; }
    }
  }

  /* ---------------------------------------------------------------- one frame */
  frame() {
    const t = this.clock(), el = clamp(t - this.last, 0, .1), { S, C, F, P, G } = this, E = this.el;
    this.last = t;
    if (this.leaving && t >= this.leaveAt) { this.leaving = false; this.hide(); }
    if (t >= this.pointAt) { this.pointAt = Infinity; this.pointing = true; }
    if (t >= this.unpointAt) { this.unpointAt = Infinity; this.pointing = false; }
    if (t >= this.pressAgain) { this.pressAgain = Infinity; this.pressUntil = t + .075; }
    const n = Math.max(1, Math.round(el * 1000)), dt = el / n;
    if (el > 0) for (let i = 0; i < n; i++) { this._step(dt, t - el + dt * (i + 1)); this.trail.push([S.x, S.y, S.th]); }
    if (this.trail.length > 60) this.trail.splice(0, this.trail.length - 60);
    const sp = Math.hypot(S.vx, S.vy), fast = Math.min(1, sp / 1600), chat = clamp(C.b, 0, 1);
    S.hv += ((this.pointing ? 1 : 0) - S.hv) * (1 - Math.exp(-el / .06));

    // Fresh out of the bubble it is a cursor for a moment, whatever it is told to do next.
    const settled = !C.on && !C.folding && chat < .02 && t > C.landed + BEAT;
    const fg = this._forge(t, el, this.manual === "thinking" && settled);
    let st = this.manual || (t < this.actUntil ? this.act : sp > 260 ? "moving" : S.hv > .5 ? "pointing" : "agent");
    if (st === "thinking" && !settled) st = "agent";
    if (F.phase === "wait" || (F.phase === "unforge" && t - F.t0 < FORGE * .6)) st = "thinking";
    const label = st === "agent" && !settled && this.manual === "thinking" ? "On it" : st !== "thinking" && st !== "agent" && this.note ? this.note : LABEL[st];
    const tagOn = chat < .35 && !C.on && !this.leaving && (this.vis.on || this.shown);
    if (tagOn && st + label !== this.shown) {
      this.shown = st + label; this.shownAt = t;
      E.tag.className = "wac-tag " + (st === "done" || st === "needs" ? st : "");
      E.tag.firstElementChild.innerHTML = GLYPH[st]; E.tag.lastElementChild.textContent = label;
    }
    if (!tagOn) this.shown = "";
    const age = t - this.shownAt, pop = .9 + .1 * springStep(age, 5.5, .55), W = this.root.clientWidth, H = this.root.clientHeight;
    // Keep the tag on screen when the cursor is near the right or bottom edge.
    const tx = Math.min(S.tx + .4 * this.size, W - E.tag.offsetWidth - 8), below = S.ty + this.tagAt, ty = below + 34 > H ? S.ty - 44 : below;
    E.tag.style.transform = `translate(${tx.toFixed(1)}px,${ty.toFixed(1)}px) scale(${pop.toFixed(4)})`;
    E.tag.style.opacity = tagOn ? Math.min(1, .2 + age / .12).toFixed(3) : 0;

    const tilt = (th) => { const m = P.maxDeg * RAD; return m * Math.tanh(th / m) / RAD * (1 - chat); };
    const snap = this.cell ? (v) => Math.round(v * 2) / 2 : (v) => +v.toFixed(2);
    const seen = this.vis.on ? 1 : 1 - clamp((t - this.vis.at) / .22, 0, 1);
    this.root.style.opacity = seen.toFixed(3);
    E.cur.style.transform = `translate(${snap(S.x)}px,${snap(S.y)}px) rotate(${this.cell ? 0 : tilt(S.th).toFixed(2)}deg) scale(${(S.p * fg.land * (.9 + .1 * seen)).toFixed(4)})`;
    this._draw(fg, t);
    const glow = 1 + (.1 - .05 * chat) * Math.sin(TAU * t / 1.8) + .35 * fast + .3 * S.hv + .16 * Math.exp(-(t - this.keyAt) / .09) + .3 * fg.m + .45 * Math.exp(-Math.max(0, t - this.flashAt) / .16) * (t >= this.flashAt);
    E.halo.style.opacity = clamp(glow / 1.3, 0, 1).toFixed(3);
    E.ghosts.forEach((g, i) => {
      const h = this.trail[Math.max(0, this.trail.length - 1 - (i + 1) * (this.cell ? 12 : 6))];
      const a = h && fast > .04 && fg.m < .05 && chat < .05 ? (this.cell ? .4 : .26) * fast * (1 - (i + 1) / 5) : 0;
      g.style.opacity = a.toFixed(3);
      if (a > 0) g.style.transform = `translate(${snap(h[0])}px,${snap(h[1])}px) rotate(${this.cell ? 0 : tilt(h[2]).toFixed(2)}deg)`;
    });
    const bOn = (st === "done" || st === "needs") && F.phase === "idle" && chat < .02;
    if (bOn && this.badgeKind !== st) { this._badge(st); this.badgeAt = t; }
    E.badge.style.transform = `scale(${bOn ? Math.max(0, springStep(t - Math.max(this.badgeAt, F.landAt) - .04, 4.2, .42)).toFixed(4) : 0})`;
    E.ring.style.opacity = (S.hv * .9 * (1 - fg.m) * (1 - chat)).toFixed(3);
    E.ring.style.transform = `translate(${(S.x - this.rr).toFixed(1)}px,${(S.y - this.rr).toFixed(1)}px)`;
    E.caps.classList.toggle("on", st === "scroll"); E.caps.classList.toggle("up", this.dir < 0); E.caps.classList.toggle("dn", this.dir > 0);
    E.caps.style.transform = `translate(${(S.x - this.size - 11).toFixed(1)}px,${(S.y - .4 * this.size).toFixed(1)}px)`;
    this._drawChat(t);

    const still = sp < 5 && Math.abs(C.bv) < .01 && Math.abs(C.wv) < 2 && Math.abs(C.hv) < 2 && Math.abs(S.thv) < .02 && Math.abs(S.pv) < .02 && t > C.openAt + .1;
    // Waiting on the model or on you: ~15 frames a second is plenty, and it leaves the GPU to the model.
    this.calm = still && (F.phase === "spin" || (F.phase === "idle" && ["agent", "needs", "done"].includes(st))) && t - this.shownAt > 1 && t - this.flashAt > 1;
    return this.calm;
  }

  _drawChat(t) {
    const C = this.C, E = this.el, up = C.on || C.b > 5e-4 || C.folding;
    if (up !== this.wide) this._stage(up);
    if (up !== this.chatUp) { this.chatUp = up; E.chat.style.visibility = up ? "visible" : "hidden"; }
    if (!up) return;
    const open = C.on ? smooth(.45, .95, C.b * C.w / C.W) : 1 - smooth(0, .16, t - C.closedAt);
    const slide = C.on ? -10 * (1 - open) : -26 * (1 - open);
    E.chat.style.opacity = open.toFixed(3);
    E.chat.style.transform = slide ? `translateX(${slide.toFixed(1)}px)` : "none";
    const settled = C.on && Math.abs(C.w - C.W) < .5 && Math.abs(C.h - C.H) < .5;
    E.chat.style.clipPath = settled ? "none" : `inset(0 ${Math.max(0, C.W - C.w + 6 + slide).toFixed(1)}px 0 0)`;
    E.chat.style.height = Math.max(C.base, C.h).toFixed(1) + "px";
  }

  /* ---------------------------------------------------------------- typing */
  _listen() {
    const { input, send } = this.el;
    this.el.chat.style.width = this.C.W + "px";
    this.el.chat.style.visibility = "hidden";
    this.el.chat.style.opacity = this.root.style.opacity = 0;  // until the first frame
    this.chatUp = false;
    if (this.opts.demo) { input.tabIndex = send.tabIndex = -1; input.readOnly = true; return; }
    input.addEventListener("input", () => { this.keyAt = this.clock(); this._fit(); this.wake(); });
    input.addEventListener("keydown", (ev) => {
      if (ev.isComposing || ev.keyCode === 229) return;  // Return picks a word in Japanese, Chinese… input
      if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); this.submit(); }
      else if (ev.key === "Escape") { ev.preventDefault(); this.text = ""; this.opts.onCancel?.(); }
    });
    send.addEventListener("mousedown", (ev) => ev.preventDefault());  // the field keeps the focus
    send.addEventListener("click", () => this.submit());
  }

  get text() { return this.el.input.value; }
  set text(v) { this.el.input.value = v; this._fit(); }

  /* The bubble grows with the text, up to five lines. */
  _fit() {
    const i = this.el.input, C = this.C;
    if (!i) return;
    this.el.send.classList.toggle("ready", !!i.value.trim());
    i.style.height = "0px";
    const line = parseFloat(getComputedStyle(i).lineHeight) || 22, lines = clamp(Math.round(i.scrollHeight / line), 1, 5);
    i.style.height = lines * line + "px";
    C.H = C.base + (lines - 1) * line;
    this.opts.onResize?.();
  }

  submit() {
    const text = this.text.trim();
    if (!this.C.on) return;
    if (!text) { this.S.vx += 260; this.wake(); return; }  // nothing to do yet: a small shake
    this.fold();
    this.opts.onSubmit?.(text);
  }

  /* The cursor's box around its tip, at rest: [left, top, right, bottom]. */
  bounds() { const x = this.shape.map((p) => p[0]), y = this.shape.map((p) => p[1]); return [Math.min(...x), Math.min(...y), Math.max(...x), Math.max(...y)]; }

  /* Back to a plain, unseen cursor at once. */
  reset() {
    const C = this.C;
    Object.assign(C, { on: false, folding: false, landed: -9, closedAt: -9, openAt: 0, b: 0, bv: 0, w: BLOB, wv: 0, h: C.base, hv: 0 });
    Object.assign(this.F, { phase: "idle", psi: 0, landAt: -9 });
    this.manual = this.note = this.act = ""; this.actUntil = 0; this.fly = null; this.pointing = this.leaving = false;
    this.pointAt = this.unpointAt = this.pressAgain = Infinity; this.S.hv = 0;
    this.vis = { on: false, at: -9 };
    this.text = "";
  }

  /* ---------------------------------------------------------------- what it can be told to do; x, y in CSS px */
  place(x, y) {
    Object.assign(this.S, { x, y, tx: x, ty: y, vx: 0, vy: 0, tvx: 0, tvy: 0, th: 0, thv: 0 });
    this.hold = [x, y]; this.fly = null; this.trail = [];
    this.show(true);
  }
  show(pop) {
    if (!this.vis.on && pop) { this.S.p = .35; this.S.pv = 0; this.flashAt = this.clock(); }
    this.vis = { on: true, at: this.clock() }; this.leaving = false;
    this.wake();
  }
  hide() { if (this.vis.on) this.vis = { on: false, at: this.clock() }; this.wake(); }

  /* Turn into the chat with the tip at x, y: from nothing, or from wherever the cursor is now. */
  unfold(x, y) {
    const t = this.clock(), was = this.vis.on, C = this.C;
    this.manual = ""; this.note = ""; this.act = ""; this.actUntil = 0; this.pointing = false; this.leaving = false;
    if (was) this.move(x, y, .3); else this.place(x, y);
    this.pointAt = Infinity;
    C.on = true; C.folding = false; C.openAt = t + (was ? .16 : reduced ? 0 : .07);
    this._fit();
    if (!this.opts.demo) { this.el.chat.style.visibility = "visible"; this.chatUp = true; this.el.input.focus({ preventScroll: true }); this.el.input.select(); }
    this.wake();
  }
  /* Fold the chat back into the cursor. */
  fold() {
    const C = this.C;
    if (!C.on) return;
    C.on = false; C.folding = true; C.closedAt = this.clock(); C.w0 = C.w; C.h0 = C.h; this.flashAt = this.clock() + FOLD;
    this.el.input.blur();
    this.wake();
  }

  /* Fold up and go away: the chat was closed without a request. */
  dismiss() { this.fold(); this.manual = ""; this.leaving = true; this.leaveAt = this.clock() + FOLD * .85; }

  move(x, y, dur, text) {
    const t = this.clock(), a = this._target(t);
    this.bend = -this.bend; this.manual = ""; this.note = text || ""; this.pointing = false;
    this.fly = { t0: t, dur, a, b: [x, y], bend: .14 * this.bend }; this.hold = [x, y];
    this.pointAt = t + dur;
    this.wake();
  }
  click(kind) {
    const t = this.clock();
    this.pressUntil = t + .075; this._ripple(0);
    if (kind === "double") { this._ripple(.14); this.pressAgain = t + .14; }
    this._act(kind === "double" ? "double" : kind === "right" ? "right" : "click", .8);
    this.unpointAt = t + .5;
  }
  key(text) { this.keyAt = this.clock(); this.manual = ""; this.pointing = false; this.note = text || ""; this._act("typing", .7); }
  scroll(dir, text) { this.dir = dir; this.manual = ""; this.note = text || ""; this._act("scroll", .7); }
  think() { this._be("thinking", ""); }
  done(text) { this._be("done", text); }
  needs(text) { this._be("needs", text); }
  idle() { this._be("", ""); }
  _be(state, text) {
    this.manual = state; this.note = text || ""; this.pointing = false; this.pointAt = Infinity;
    if (state === "done" || state === "needs") { this._badge(state); this.badgeAt = this.clock(); }
    this.wake();
  }
  _act(a, s) { this.act = a; this.actUntil = this.clock() + s; this.wake(); }
  _ripple(delay) {
    const r = .62 * this.size, e = document.createElement("div");
    e.className = "wac-rip";
    e.style.cssText = `width:${2 * r}px;height:${2 * r}px;left:${this.S.x - r}px;top:${this.S.y - r}px;opacity:0`;
    this.root.insertBefore(e, this.el.ring);
    e.animate([{ transform: "scale(.12)", opacity: 1 }, { transform: "scale(1)", opacity: 0 }],
      { duration: reduced ? 300 : 620, delay: delay * 1000, easing: this.cell ? "steps(6)" : "cubic-bezier(.2,.8,.3,1)" }).onfinish = () => e.remove();
  }

  /* ---------------------------------------------------------------- the loop */
  start() {
    if (this.running) return;
    this.running = true; this.last = this.clock();
    const loop = () => {
      this.raf = this.nap = 0;
      if (!this.running) return;
      if (!this.vis.on && this.clock() > this.vis.at + .3) { this.frame(); this.running = false; return; }  // gone: stop drawing
      const next = () => { this.raf = requestAnimationFrame(loop); };
      if (this.frame()) this.nap = setTimeout(next, 55); else next();
    };
    this.raf = requestAnimationFrame(loop);
  }
  stop() { this.running = false; cancelAnimationFrame(this.raf); clearTimeout(this.nap); this.raf = this.nap = 0; }
  wake() {
    if (this.opts.clock || this.opts.paused) return;
    if (!this.running) { this.start(); return; }
    if (this.nap) { clearTimeout(this.nap); this.nap = 0; this.stop(); this.start(); }
  }
}

window.WACursors = { designs: DESIGNS.map(({ id, name, about }) => ({ id, name, about })), Cursor };
})();
