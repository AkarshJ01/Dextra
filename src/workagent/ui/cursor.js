// The WorkAgent cursor on the real screen. overlay.py calls window.WA; the drawing and motion are in cursors.js.
// Positions are CSS px from the display's top-left corner, which are the same as screen points.
"use strict";
{
const $ = (id) => document.getElementById(id);
const post = (type, data = {}) => window.webkit?.messageHandlers?.wa?.postMessage(JSON.stringify({ type, ...data }));
const WIDTH = 440, MARGIN = 16, TALLEST = 160;  // the chat; TALLEST: five lines of text

let cur = null, tip = [0, 0];
// Where the chat is: overlay.py lets clicks through everywhere else.
const report = () => { if (cur?.C.on) post("chat", { x: tip[0], y: tip[1], w: cur.C.W, h: cur.C.H }); };
const caption = (text, stop) => { $("cap").textContent = text; $("stop").textContent = stop || ""; $("caption").classList.toggle("on", !!text); };

cur = new WACursors.Cursor($("fx"), {
  width: WIDTH,
  onSubmit(text) { cur.text = ""; post("submit", { text }); },
  onCancel() { post("cancel"); },
  onResize: report,
});

window.WA = {
  design(id) { cur.setDesign(id); },
  // Open the chat in the middle of the lower half of a w × h screen, with room below for all its lines.
  chat(w, h) {
    tip = [Math.round((w - WIDTH) / 2), Math.round(Math.min(h * 0.72, h - TALLEST - MARGIN))];
    caption("");
    cur.unfold(...tip);
    report();
  },
  dismiss() { cur.dismiss(); },
  hide() { cur.hide(); caption(""); },
  place: (x, y) => cur.place(x, y),
  move: (x, y, dur, text) => cur.move(x, y, dur, text),
  click: (kind) => cur.click(kind),
  key: (text) => cur.key(text),
  scroll: (dir, text) => cur.scroll(dir, text),
  think: () => cur.think(),
  done: (text) => cur.done(text),
  needs: (text) => cur.needs(text),
  idle: () => cur.idle(),
  caption,
};
post("ready");
}
