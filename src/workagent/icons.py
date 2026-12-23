"""Image classification: what does an icon mean?

Icon-only controls (a gear, a trash can, a share arrow, …) often have no text label, and vision-only
boxes never do.  To tell what they are we embed a crop of each one with a CLIP image encoder
(Apple's MobileCLIP2-S2) and find the nearest neighbours in a *gallery* rendered on first use:

* Apple's SF Symbols – the icon set macOS and many web/Electron apps use – grouped into ~90 meanings
  (settings, search, share, delete, back, …), each drawn in several sizes, weights and colour schemes;
* "non-action" images – real app icons from /Applications, file/folder icons and colour dots – so
  those are recognised as what they are instead of being forced into the nearest icon meaning.

Image-to-image matching was far more accurate than CLIP text prompts on real screenshots
(19/21 vs 12/21 on a labelled set taken from macOS Finder / Notes / System Settings / Terminal).
Directional pairs (back/forward, expand/collapse) are settled by also embedding the mirrored crop.
The gallery embeddings are cached in ~/.cache/workagent.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from .elements import Display, Element

MODEL_NAME = "MobileCLIP2-S2"
PRETRAINED = "dfndr2b"
CACHE_DIR = Path.home() / ".cache" / "workagent"
GALLERY_PX = 64
GALLERY_VERSION = 3
BATCH_BUCKETS = (8, 16, 32, 48)


@dataclass(frozen=True)
class IconClass:
    symbols: tuple[str, ...]
    action: str  # what clicking it usually does
    effect: str  # navigate | open | toggle | create | destructive | dismiss | menu | media | input | info | share
    title: str = ""  # display name (defaults to the class key)


def _c(symbols: str, action: str, effect: str, title: str = "") -> IconClass:
    return IconClass(tuple(symbols.split()), action, effect, title)


# Meaning → SF Symbols that draw it.  Order inside a class does not matter.
ICON_CLASSES: dict[str, IconClass] = {
    "settings": _c("gearshape gearshape.fill gear gearshape.2", "Opens settings / preferences", "open", "Settings (gear)"),
    "adjust": _c("slider.horizontal.3 slider.vertical.3", "Opens adjustment or filter options", "open", "Adjust (sliders)"),
    "search": _c("magnifyingglass", "Starts a search (opens or focuses a search field)", "input", "Search"),
    "close": _c("xmark xmark.circle xmark.circle.fill", "Closes or dismisses this panel, tab or item", "dismiss", "Close (×)"),
    "add": _c("plus plus.circle plus.circle.fill plus.square", "Adds or creates a new item", "create", "Add (+)"),
    "remove": _c("minus minus.circle minus.circle.fill", "Removes the selected item", "destructive", "Remove (−)"),
    "delete": _c("trash trash.fill trash.circle", "Deletes the item (usually moves it to the Trash)", "destructive", "Delete (trash)"),
    "share": _c("square.and.arrow.up", "Opens the Share menu (AirDrop, Mail, Messages, copy link, …)", "share", "Share"),
    "download": _c("arrow.down.circle square.and.arrow.down arrow.down.to.line icloud.and.arrow.down",
                   "Downloads or saves a copy", "open", "Download"),
    "upload": _c("icloud.and.arrow.up arrow.up.circle arrow.up.to.line", "Uploads a file", "open", "Upload"),
    "more": _c("ellipsis ellipsis.circle ellipsis.circle.fill", "Shows a menu with more options", "menu", "More (…)"),
    "menu": _c("line.3.horizontal", "Opens the navigation / side menu", "menu", "Menu (≡)"),
    "back": _c("chevron.left arrow.left chevron.backward arrow.backward chevron.left.circle",
               "Goes back to the previous page or view", "navigate", "Back"),
    "forward": _c("chevron.right arrow.right chevron.forward arrow.forward chevron.right.circle",
                  "Goes forward / to the next page or view", "navigate", "Forward"),
    "dropdown": _c("chevron.down chevron.up.chevron.down chevron.down.circle",
                   "Opens a drop-down list or expands this section", "menu", "Drop-down (⌄)"),
    "collapse": _c("chevron.up chevron.up.circle", "Collapses this section (or scrolls up)", "toggle", "Collapse (⌃)"),
    "refresh": _c("arrow.clockwise arrow.triangle.2.circlepath arrow.clockwise.circle", "Reloads / refreshes the content", "navigate", "Refresh"),
    "undo": _c("arrow.uturn.backward arrow.uturn.left arrow.counterclockwise", "Undoes the last change", "navigate", "Undo"),
    "redo": _c("arrow.uturn.forward arrow.uturn.right", "Redoes the last undone change", "navigate", "Redo"),
    "edit": _c("pencil square.and.pencil pencil.line pencil.circle", "Edits this item, or starts a new note / message", "input", "Edit / compose (pencil)"),
    "info": _c("info.circle info info.circle.fill", "Shows information / details about this item", "info", "Info (ⓘ)"),
    "help": _c("questionmark.circle questionmark questionmark.circle.fill", "Opens help", "info", "Help (?)"),
    "home": _c("house house.fill", "Goes to the home / start page", "navigate", "Home"),
    "account": _c("person.crop.circle person person.circle person.fill person.crop.circle.fill",
                  "Opens your account / profile", "open", "Account (person)"),
    "people": _c("person.2 person.2.fill person.3", "Shows people, contacts or who this is shared with", "open", "People"),
    "notifications": _c("bell bell.fill bell.badge", "Shows notifications", "open", "Notifications (bell)"),
    "mute_notifications": _c("bell.slash bell.slash.fill", "Turns notifications on or off", "toggle", "Mute notifications"),
    "favorite": _c("star star.fill", "Adds to favourites / bookmarks (stars it)", "toggle", "Favourite (star)"),
    "like": _c("heart heart.fill hand.thumbsup", "Likes this", "toggle", "Like (heart)"),
    "bookmark": _c("bookmark bookmark.fill book", "Bookmarks this or opens bookmarks", "toggle", "Bookmark"),
    "mail": _c("envelope envelope.fill", "Composes or opens email", "open", "Mail (envelope)"),
    "send": _c("paperplane paperplane.fill arrow.up.circle.fill", "Sends the message", "create", "Send"),
    "attach": _c("paperclip", "Attaches a file", "open", "Attach (paperclip)"),
    "play": _c("play.fill play play.circle play.circle.fill", "Starts playback", "media", "Play"),
    "pause": _c("pause.fill pause pause.circle", "Pauses playback", "media", "Pause"),
    "stop": _c("stop.fill stop.circle xmark.octagon", "Stops it (e.g. stops playback or quits a process)", "destructive", "Stop"),
    "next_track": _c("forward.fill forward.end.fill", "Skips ahead / to the next track", "media", "Next"),
    "previous_track": _c("backward.fill backward.end.fill", "Goes back / to the previous track", "media", "Previous"),
    "volume": _c("speaker.wave.2 speaker.wave.3 speaker.fill", "Changes the volume or audio output", "media", "Volume"),
    "mute": _c("speaker.slash speaker.slash.fill", "Mutes or unmutes the sound", "toggle", "Mute"),
    "mic": _c("mic mic.fill", "Turns the microphone on/off or starts voice input", "toggle", "Microphone"),
    "mic_off": _c("mic.slash mic.slash.fill", "Unmutes the microphone", "toggle", "Microphone off"),
    "camera": _c("video video.fill camera camera.fill", "Turns the camera on/off or takes a photo", "toggle", "Camera"),
    "image": _c("photo photo.on.rectangle", "Inserts or shows an image", "open", "Image"),
    "copy": _c("doc.on.doc doc.on.doc.fill", "Copies to the clipboard", "create", "Copy"),
    "paste": _c("doc.on.clipboard clipboard", "Pastes from the clipboard", "create", "Paste"),
    "document": _c("doc doc.text doc.fill", "Opens a document / file", "open", "Document"),
    "folder": _c("folder folder.fill", "Opens a folder or a file browser", "open", "Folder"),
    "new_folder": _c("folder.badge.plus", "Creates a new folder", "create", "New folder"),
    "filter": _c("line.3.horizontal.decrease.circle line.3.horizontal.decrease", "Filters the list", "menu", "Filter"),
    "sort": _c("arrow.up.arrow.down", "Changes the sort order", "menu", "Sort"),
    "grid_view": _c("square.grid.2x2 square.grid.3x3", "Shows items as a grid of icons", "toggle", "Grid view"),
    "list_view": _c("list.bullet list.dash", "Shows items as a list", "toggle", "List view"),
    "column_view": _c("rectangle.split.3x1", "Shows items in columns", "toggle", "Column view"),
    "sidebar": _c("sidebar.left sidebar.right sidebar.leading", "Shows or hides the sidebar", "toggle", "Sidebar"),
    "tag": _c("tag tag.fill", "Adds or edits tags", "menu", "Tag"),
    "lock": _c("lock lock.fill", "Locks it, or shows privacy / security options", "toggle", "Lock"),
    "unlock": _c("lock.open lock.open.fill", "Unlocks it", "toggle", "Unlock"),
    "link": _c("link", "Copies or inserts a link", "create", "Link"),
    "eject": _c("eject eject.fill", "Ejects the disk", "destructive", "Eject"),
    "split_view": _c("rectangle.split.2x1 square.split.2x1", "Splits the view into two panes", "toggle", "Split view"),
    "fullscreen": _c("arrow.up.left.and.arrow.down.right arrow.up.backward.and.arrow.down.forward",
                     "Enlarges it / enters full screen", "toggle", "Expand"),
    "exit_fullscreen": _c("arrow.down.right.and.arrow.up.left", "Shrinks it / exits full screen", "toggle", "Shrink"),
    "zoom_in": _c("plus.magnifyingglass", "Zooms in", "toggle", "Zoom in"),
    "zoom_out": _c("minus.magnifyingglass", "Zooms out", "toggle", "Zoom out"),
    "calendar": _c("calendar", "Opens a calendar / date picker", "open", "Calendar"),
    "history": _c("clock clock.arrow.circlepath", "Shows history or recent items", "open", "History (clock)"),
    "location": _c("location location.fill mappin mappin.and.ellipse", "Shows or uses a location", "open", "Location"),
    "print": _c("printer printer.fill", "Prints", "open", "Print"),
    "chat": _c("bubble.left message bubble.left.and.bubble.right text.bubble", "Opens messages / comments / chat", "open", "Chat"),
    "phone": _c("phone phone.fill", "Starts a call", "open", "Call"),
    "cart": _c("cart cart.fill bag", "Opens the shopping cart / bag", "open", "Cart"),
    "show": _c("eye eye.fill", "Shows / reveals (e.g. a hidden password)", "toggle", "Show (eye)"),
    "hide": _c("eye.slash eye.slash.fill", "Hides it", "toggle", "Hide"),
    "appearance": _c("sun.max moon circle.lefthalf.filled", "Switches light / dark appearance", "toggle", "Appearance"),
    "globe": _c("globe", "Changes language / region, or opens a web page", "menu", "Globe"),
    "power": _c("power", "Turns it off, shuts down or signs out", "destructive", "Power"),
    "sign_out": _c("rectangle.portrait.and.arrow.right door.left.hand.open", "Signs out", "destructive", "Sign out"),
    "confirm": _c("checkmark checkmark.circle checkmark.circle.fill", "Confirms / marks as done", "create", "Confirm (✓)"),
    "pin": _c("pin pin.fill", "Pins this item", "toggle", "Pin"),
    "flag": _c("flag flag.fill", "Flags this item", "toggle", "Flag"),
    "archive": _c("archivebox archivebox.fill", "Archives this item", "destructive", "Archive"),
    "reply": _c("arrowshape.turn.up.left", "Replies", "create", "Reply"),
    "forward_message": _c("arrowshape.turn.up.right", "Forwards the message", "create", "Forward message"),
    "code": _c("chevron.left.forwardslash.chevron.right", "Shows code / embeds", "open", "Code"),
    "terminal": _c("terminal", "Opens a terminal", "open", "Terminal"),
    "emoji": _c("face.smiling", "Inserts an emoji", "input", "Emoji"),
    "text_format": _c("textformat textformat.size bold", "Changes text formatting", "menu", "Text format"),
    "checklist": _c("checklist", "Inserts a checklist", "create", "Checklist"),
    "table": _c("tablecells", "Inserts a table", "create", "Table"),
    "wifi": _c("wifi", "Shows Wi-Fi status and networks", "menu", "Wi-Fi"),
    "airdrop": _c("dot.radiowaves.left.and.right", "AirDrop / nearby sharing", "share", "AirDrop"),
    "airplay": _c("airplayvideo airplayaudio", "Streams to another screen or speaker", "menu", "AirPlay"),
    "keyboard": _c("keyboard", "Keyboard / input options", "menu", "Keyboard"),
    "cloud": _c("icloud icloud.fill", "Cloud / sync status", "open", "Cloud"),
    "apple": _c("apple.logo", "Opens the Apple menu", "menu", "Apple menu"),
    "control_center": _c("switch.2", "Opens Control Center", "menu", "Control Center"),
    "battery": _c("battery.100 battery.75 battery.50", "Shows battery status", "menu", "Battery"),
    "ai": _c("sparkles wand.and.stars", "Opens AI / smart features (e.g. writing tools)", "open", "AI (sparkles)"),
    "record": _c("record.circle", "Starts recording", "media", "Record"),
}

# Gallery classes for images that are not action icons
NEGATIVE_CLASSES = {
    "app_icon": "an app icon",
    "file_icon": "a file or folder icon",
    "dot": "a colour dot / status indicator",
}

DIRECTIONAL = {"back": ("forward", "h"), "forward": ("back", "h"), "dropdown": ("collapse", "v"), "collapse": ("dropdown", "v")}
FAMILIES = [{"back", "forward"}, {"dropdown", "collapse"}, {"share", "upload"}]

SYMBOL_TO_CLASS = {sym: cls for cls, ic in ICON_CLASSES.items() for sym in ic.symbols}

ACCEPT = (0.80, 0.03)  # (min similarity, min margin over the best other meaning)
ACCEPT_STRONG = (0.88, 0.012)


def _family(c: str) -> set[str]:
    for f in FAMILIES:
        if c in f:
            return f
    return {c}


def candidate(e: Element) -> bool:
    """Elements worth classifying: small, roughly square, and without a usable text label."""
    if e.w < 7 or e.h < 7 or e.w > 90 or e.h > 90 or max(e.w, e.h) / max(1.0, min(e.w, e.h)) > 2.6:
        return False
    k = e.kind.lower()
    if any(s in k for s in ("window", "close button", "minimize", "zoom button", "full-screen", "checkbox", "switch",
                            "slider", "text", "row", "dock", "radio", "disclosure", "stepper", "password")):
        return False
    label = (e.label or "").strip()
    if _is_symbol_name(label):
        return True
    return len(label) <= 2


def _is_symbol_name(label: str) -> bool:
    """'square.and.arrow.up' or 'gear' – an SF Symbol name used as an accessibility label by a lazy app.
    Capitalised words ('Terminal', 'Calendar') are real labels, not symbol names."""
    return label in SYMBOL_TO_CLASS and (("." in label) or label.islower())


class IconClassifier:
    def __init__(self, device: str = "auto"):
        self.device = device
        self.model = None
        self.preprocess = None
        self.gallery: np.ndarray | None = None  # (N, D) normalised embeddings
        self.labels: np.ndarray | None = None  # (N,) class keys
        self.classes: list[str] = []
        self.error: str | None = None
        self.dtype = None
        self.ready = threading.Event()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ loading
    def load(self) -> None:
        try:
            import open_clip
            import torch

            from .vision import pick_device

            self.device = pick_device(self.device)
            t = time.monotonic()
            from timm.utils import reparameterize_model

            model, _, pre = open_clip.create_model_and_transforms(MODEL_NAME, pretrained=PRETRAINED)
            model = reparameterize_model(model.eval())  # fuse MobileOne branches: same outputs, ~2x faster
            self.dtype = torch.float16 if self.device == "mps" else torch.float32
            self.model = model.to(self.device).to(self.dtype).eval()
            self.preprocess = pre
            self._torch = torch
            self._load_gallery()
            self.classes = list(dict.fromkeys(self.labels.tolist()))
            for b in BATCH_BUCKETS:  # warm up the GPU kernels for every batch shape we use
                self._embed([Image.new("RGB", (40, 40), (128, 128, 128))] * b)
            print(f"[icons] {MODEL_NAME} ready on {self.device} with {len(self.labels)} gallery images "
                  f"({time.monotonic() - t:.1f}s)", flush=True)
        except Exception as e:  # pragma: no cover - environment dependent
            self.error = f"{type(e).__name__}: {e}"
            print(f"[icons] icon classifier unavailable: {self.error}", flush=True)
        finally:
            self.ready.set()

    def _cache_path(self) -> Path:
        spec = repr(sorted((k, v.symbols) for k, v in ICON_CLASSES.items())) + repr(NEGATIVE_CLASSES)
        spec += f"{GALLERY_VERSION}{GALLERY_PX}{platform.mac_ver()[0]}{MODEL_NAME}{PRETRAINED}{self.dtype}"
        h = hashlib.sha1(spec.encode()).hexdigest()[:12]
        return CACHE_DIR / f"icon-gallery-{MODEL_NAME}-{h}.npz"

    def _load_gallery(self) -> None:
        path = self._cache_path()
        if path.exists():
            data = np.load(path)
            self.gallery = data["emb"].astype(np.float32)
            self.labels = data["labels"]
            return
        t = time.monotonic()
        print("[icons] building the icon gallery (first run only)…", flush=True)
        images, labels = render_gallery()
        emb = self._embed(images)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, emb=emb.astype(np.float16), labels=np.array(labels))
        self.gallery, self.labels = emb, np.array(labels)
        print(f"[icons] gallery of {len(labels)} images built in {time.monotonic() - t:.1f}s", flush=True)

    def _embed(self, images: list[Image.Image], batch: int = 48) -> np.ndarray:
        torch = self._torch
        out = []
        with self._lock, torch.no_grad():
            for i in range(0, len(images), batch):
                chunk = [self.preprocess(im) for im in images[i : i + batch]]
                n = len(chunk)
                # The GPU backend compiles kernels per batch shape: pad to a few fixed sizes (warmed up at load).
                size = next(b for b in BATCH_BUCKETS if b >= n)
                chunk += [chunk[-1]] * (size - n)
                x = torch.stack(chunk).to(self.device, self.dtype)
                f = self.model.encode_image(x)[:n]
                out.append(torch.nn.functional.normalize(f.float(), dim=-1).cpu().numpy())
        return np.concatenate(out) if out else np.zeros((0, 1), dtype=np.float32)

    # ------------------------------------------------------------------ inference
    def classify(self, image: Image.Image, elements: list[Element], display: Display) -> int:
        """Set ``icon`` / ``icon_score`` on icon-like elements. Returns how many were classified."""
        # A label that is literally an SF Symbol name ("square.and.arrow.up") already says what it is.
        todo = []
        for e in elements:
            if not candidate(e):
                continue
            label = (e.label or "").strip()
            if _is_symbol_name(label):
                e.icon, e.icon_score = SYMBOL_TO_CLASS[label], 1.0
                e.label = ""
                continue
            todo.append(e)
        if not todo or self.model is None or self.gallery is None:
            return 0
        crops = [_crop(image, e, display) for e in todo]
        Q = self._embed(crops)
        cls_idx = {c: np.where(self.labels == c)[0] for c in self.classes}
        S = Q @ self.gallery.T
        pers = [{c: float(S[i, idx].max()) for c, idx in cls_idx.items()} for i in range(len(todo))]
        # Mirrored crops settle direction (back vs forward, expand vs collapse); only needed for those.
        flip_of: dict[int, dict[str, float]] = {}
        need = [i for i, per in enumerate(pers) if max(per, key=per.get) in DIRECTIONAL]
        if need:
            flipped = []
            for i in need:
                axis = DIRECTIONAL[max(pers[i], key=pers[i].get)][1]
                tr = Image.Transpose.FLIP_LEFT_RIGHT if axis == "h" else Image.Transpose.FLIP_TOP_BOTTOM
                flipped.append(crops[i].transpose(tr))
            F = self._embed(flipped) @ self.gallery.T
            for j, i in enumerate(need):
                flip_of[i] = {c: float(F[j, cls_idx[c]].max()) for c in DIRECTIONAL if c in cls_idx}
        count = 0
        for i, e in enumerate(todo):
            per = pers[i]
            ranked = sorted(per.items(), key=lambda kv: -kv[1])
            best, sim = ranked[0]
            fam = _family(best)
            other = next((s for c, s in ranked[1:] if c not in fam), 0.0)
            margin = sim - other
            if best in DIRECTIONAL and i in flip_of:  # the mirrored crop should look like the opposite
                opp = DIRECTIONAL[best][0]
                fl = flip_of[i]
                if (per[best] - per[opp]) - (fl[best] - fl[opp]) < 0:
                    best = opp
            elif len(fam) > 1:
                best = max(fam, key=lambda c: per.get(c, 0.0))
            ok = (sim >= ACCEPT[0] and margin >= ACCEPT[1]) or (sim >= ACCEPT_STRONG[0] and margin >= ACCEPT_STRONG[1])
            if best in NEGATIVE_CLASSES:
                ok = sim >= 0.75
            if not ok:
                continue
            e.icon = best
            e.icon_score = float(np.clip((sim - 0.70) / 0.25, 0, 1) * 0.6 + np.clip(margin / 0.15, 0, 1) * 0.4)
            if best in ICON_CLASSES and len((e.label or "").strip()) <= 2:
                e.label = ""  # OCR read the glyph itself as a letter ("X", "Q", "+")
            count += 1
        return count


def _crop(image: Image.Image, e: Element, display: Display) -> Image.Image:
    x1, y1 = display.to_image(e.x, e.y)
    x2, y2 = display.to_image(e.x + e.w, e.y + e.h)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    side = max(x2 - x1, y2 - y1) * 1.12 + 2
    box = (int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))
    return image.crop(box).convert("RGB")


# ---------------------------------------------------------------------------- gallery rendering

_SCHEMES = [  # (background, foreground) in sRGB 0..1
    ((0.16, 0.16, 0.17), (0.86, 0.86, 0.87)),
    ((0.25, 0.25, 0.26), (0.97, 0.97, 0.97)),
    ((1.0, 1.0, 1.0), (0.25, 0.25, 0.27)),
    ((0.93, 0.93, 0.94), (0.0, 0.48, 1.0)),
]
_FRACS = (0.38, 0.55)


def _bitmap(px: int, bg, draw) -> Image.Image:
    import AppKit

    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, px, px, 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0
    )
    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    AppKit.NSGraphicsContext.saveGraphicsState()
    try:
        AppKit.NSGraphicsContext.setCurrentContext_(ctx)
        AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*bg, 1.0).setFill()
        AppKit.NSRectFill(((0, 0), (px, px)))
        draw()
        ctx.flushGraphics()
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, None)
    return Image.open(io.BytesIO(bytes(data))).convert("RGB")


def _draw_centered(img, px: int, frac: float):
    s = img.size()
    scale = (px * frac) / max(s.width, s.height, 1)
    w, h = s.width * scale, s.height * scale
    img.drawInRect_(((px / 2 - w / 2, px / 2 - h / 2), (w, h)))


def render_symbol(name: str, px: int, frac: float, weight, bg, fg) -> Image.Image | None:
    import AppKit

    img = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
    if img is None:
        return None
    cfg = AppKit.NSImageSymbolConfiguration.configurationWithPointSize_weight_(px * frac, weight)
    color = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*fg, 1.0)
    cfg = cfg.configurationByApplyingConfiguration_(AppKit.NSImageSymbolConfiguration.configurationWithPaletteColors_([color]))
    img = img.imageWithSymbolConfiguration_(cfg)

    def draw():
        s = img.size()
        img.drawInRect_(((px / 2 - s.width / 2, px / 2 - s.height / 2), (s.width, s.height)))

    return _bitmap(px, bg, draw)


def _app_icon_paths(limit: int = 70) -> list[str]:
    paths = []
    for root in ("/Applications", "/System/Applications", "/System/Applications/Utilities"):
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        paths += [os.path.join(root, n) for n in names if n.endswith(".app")]
    return paths[:limit]


def render_gallery() -> tuple[list[Image.Image], list[str]]:
    import AppKit
    import objc

    images: list[Image.Image] = []
    labels: list[str] = []
    weights = (AppKit.NSFontWeightRegular, AppKit.NSFontWeightSemibold)
    with objc.autorelease_pool():
        for cls, ic in ICON_CLASSES.items():
            for sym in ic.symbols:
                for weight in weights:
                    for bg, fg in _SCHEMES:
                        for frac in _FRACS:
                            im = render_symbol(sym, GALLERY_PX, frac, weight, bg, fg)
                            if im is None:
                                break
                            images.append(im)
                            labels.append(cls)
        ws = AppKit.NSWorkspace.sharedWorkspace()
        bgs = (_SCHEMES[0][0], _SCHEMES[2][0])
        for p in _app_icon_paths():
            icon = ws.iconForFile_(p)
            for bg in bgs:
                for frac in (0.6, 0.9):
                    images.append(_bitmap(GALLERY_PX, bg, lambda: _draw_centered(icon, GALLERY_PX, frac)))
                    labels.append("app_icon")
        home = str(Path.home())
        file_paths = [home, os.path.join(home, "Documents"), os.path.join(home, "Downloads"), "/Applications", "/Library",
                      "/System/Library/CoreServices/Finder.app/Contents/Info.plist"]
        for ext in ("pdf", "txt", "png", "zip", "mov", "mp3", "html", "py", "docx", "xlsx"):
            file_paths.append("." + ext)
        for p in file_paths:
            icon = ws.iconForFileType_(p[1:]) if p.startswith(".") else ws.iconForFile_(p)
            if icon is None:
                continue
            for bg in bgs:
                for frac in (0.55, 0.85):
                    images.append(_bitmap(GALLERY_PX, bg, lambda: _draw_centered(icon, GALLERY_PX, frac)))
                    labels.append("file_icon")
        colors = [(1, 0.27, 0.23), (1, 0.62, 0.04), (1, 0.84, 0.04), (0.2, 0.78, 0.35), (0.0, 0.48, 1.0),
                  (0.69, 0.32, 0.87), (0.56, 0.56, 0.58)]
        for col in colors:
            for bg in bgs:
                for frac in (0.25, 0.45):

                    def draw(col=col, frac=frac):
                        r = GALLERY_PX * frac
                        AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(*col, 1.0).setFill()
                        AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                            ((GALLERY_PX / 2 - r / 2, GALLERY_PX / 2 - r / 2), (r, r))
                        ).fill()

                    images.append(_bitmap(GALLERY_PX, bg, draw))
                    labels.append("dot")
    return images, labels


def icon_title(cls: str) -> str:
    if cls in ICON_CLASSES:
        return ICON_CLASSES[cls].title or cls.replace("_", " ")
    return NEGATIVE_CLASSES.get(cls, cls.replace("_", " "))
