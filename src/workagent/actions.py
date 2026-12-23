"""Decide what happens when you click each element.

Evidence is used in order of reliability.  The first source that can explain the element sets the
action; the others only add notes (state, shortcut, URL, menu contents):

1. **Tooltip** – the app's own help text for the control (AXHelp).  Written by the developer to
   describe exactly what the control does.
2. **Role + state** from the Accessibility API – a checkbox that is on will turn *off*; a menu-bar
   item opens a menu whose items we list; a link has a URL; a Dock item launches or switches to an
   app; window buttons close / minimise / zoom; pop-ups show their current choice.
3. **Context knowledge** – where the control lives: a sidebar row shows that location, a System
   Settings sidebar row opens that pane, macOS menu-bar extras, dialog buttons, browser tabs.
4. **The label's words** – a lexicon of common commands (Save, Cancel, Delete, Share, Learn more …),
   verb-first labels ("Export Selection…" → "Exports the selection – a dialog opens first", using the
   macOS convention that "…" means more input is needed), and noun labels ("Downloads" → opens it).
5. **The icon** – the image classifier's meaning for icon-only controls (gear → settings, …).
6. **Fallback** by element type.

Each element gets ``action`` (one sentence), ``action_source``, ``confidence`` (0–1), ``effect`` (a
category used for colour-coding: navigate, open, toggle, input, create, destructive, dismiss, menu,
media, select, share, info, confirm, window, app, link) and ``notes``.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from .elements import Element
from .icons import ICON_CLASSES, NEGATIVE_CLASSES, icon_title

# --------------------------------------------------------------------------- lexicon

# Exact (normalised) labels → (what clicking does, effect)
LEXICON: dict[str, tuple[str, str]] = {}


def _lex(keys: str, action: str, effect: str) -> None:
    for k in keys.split("|"):
        LEXICON[k.strip()] = (action, effect)


_lex("ok|okay|done|got it|confirm|apply|finish|save changes", "Confirms and applies your changes (closes the dialog if this is one)", "confirm")
_lex("cancel", "Closes this without applying any changes", "dismiss")
_lex("close|dismiss|not now|no thanks|maybe later|later|close window|close tab", "Closes / dismisses this", "dismiss")
_lex("save", "Saves your changes", "confirm")
_lex("save as", "Saves a copy under a new name or location (opens a save dialog)", "open")
_lex("don't save|dont save|discard|discard changes", "Closes without saving – your unsaved changes are lost", "destructive")
_lex("move to trash|move to bin", "Moves the selected item to the Trash (you can still restore it from there)", "destructive")
_lex("empty trash|empty bin", "Permanently deletes everything in the Trash", "destructive")
_lex("delete|remove|trash|erase|delete all|remove all", "Deletes / removes the selected item – may not be undoable", "destructive")
_lex("clear|clear all|reset|reset to defaults|restore defaults|revert", "Clears or resets the values back to their defaults", "destructive")
_lex("add|new|create|plus|add new|create new", "Adds / creates a new item", "create")
_lex("edit|rename|modify|change", "Lets you edit / rename this item", "input")
_lex("open", "Opens the selected item", "open")
_lex("share", "Opens the Share menu (AirDrop, Mail, Messages, copy link, …)", "share")
_lex("send|submit|post|publish", "Sends / submits what you entered", "create")
_lex("reply|reply all|comment|respond", "Starts a reply", "create")
_lex("search|find|go", "Runs the search / goes to what you typed", "input")
_lex("back|go back|previous|prev|‹|<", "Goes back to the previous page or view", "navigate")
_lex("forward|go forward|next|›|>", "Goes forward / to the next page or item", "navigate")
_lex("continue|proceed|next step|get started|start|begin|let's go", "Continues to the next step", "navigate")
_lex("skip|skip for now", "Skips this step", "navigate")
_lex("refresh|reload|sync|sync now|update", "Reloads / refreshes the content", "navigate")
_lex("settings|preferences|options|configure|customize|customise|setup|set up", "Opens settings / preferences", "open")
_lex("help|support|faq|?|get help", "Opens help / support", "info")
_lex("learn more|more info|details|read more|show details|info|get info|about|more details", "Shows more information (often opens a web page or detail view)", "info")
_lex("see more|show more|see all|view all|show all|expand|more", "Shows more items / options", "menu")
_lex("show less|collapse|less", "Collapses this to show less", "toggle")
_lex("log in|sign in|login|signin", "Starts signing in to your account", "open")
_lex("sign up|register|create account|join|join now", "Starts creating a new account", "open")
_lex("log out|sign out|logout|signout", "Signs you out of your account", "destructive")
_lex("download|download now", "Downloads the file", "open")
_lex("upload|upload file|attach|attach file|choose file|browse|browse files|select file|choose files", "Opens a file picker to choose a file", "open")
_lex("export", "Exports the content to a file (asks where to save)", "open")
_lex("import", "Imports from a file (opens a file picker)", "open")
_lex("print", "Opens the Print dialog", "open")
_lex("copy|copy link|copy to clipboard", "Copies it to the clipboard", "create")
_lex("paste", "Pastes from the clipboard", "create")
_lex("cut", "Cuts the selection to the clipboard", "create")
_lex("undo", "Undoes the last change", "navigate")
_lex("redo", "Redoes the last undone change", "navigate")
_lex("duplicate", "Makes a copy of the item", "create")
_lex("archive", "Archives the item (removes it from this list)", "destructive")
_lex("pin|pin to top", "Pins the item so it stays at the top", "toggle")
_lex("unpin", "Unpins the item", "toggle")
_lex("star|favorite|favourite|add to favorites|bookmark|save for later", "Adds it to your favourites / bookmarks", "toggle")
_lex("like|upvote", "Likes it", "toggle")
_lex("follow|subscribe", "Follows / subscribes – you'll get updates", "toggle")
_lex("unfollow|unsubscribe", "Stops following / unsubscribes", "toggle")
_lex("mute|unmute", "Mutes or unmutes it", "toggle")
_lex("play|resume", "Starts playback", "media")
_lex("pause", "Pauses playback", "media")
_lex("stop", "Stops it", "destructive")
_lex("record", "Starts recording", "media")
_lex("allow|allow once|allow while using app|accept|agree|i agree|accept all|yes", "Allows / accepts the request", "confirm")
_lex("deny|don't allow|dont allow|decline|reject|reject all|no|disagree", "Declines the request", "dismiss")
_lex("install|get|install now", "Installs it", "create")
_lex("uninstall", "Uninstalls it", "destructive")
_lex("restart|restart now|relaunch", "Restarts it", "destructive")
_lex("shut down|shutdown|power off", "Shuts the computer down", "destructive")
_lex("quit|exit|force quit", "Quits the app", "destructive")
_lex("minimize|minimise", "Minimises the window into the Dock", "window")
_lex("maximize|maximise|zoom|full screen|fullscreen|enter full screen", "Enlarges the window / enters full screen", "window")
_lex("zoom in", "Zooms in", "toggle")
_lex("zoom out", "Zooms out", "toggle")
_lex("select all", "Selects everything", "select")
_lex("filter|filters", "Filters what is shown", "menu")
_lex("sort|sort by", "Changes the sort order", "menu")
_lex("buy|buy now|purchase|checkout|check out|pay|place order", "Starts a purchase / payment", "confirm")
_lex("add to cart|add to bag|add to basket", "Adds the item to your cart", "create")
_lex("retry|try again", "Tries the action again", "navigate")
_lex("connect", "Connects", "toggle")
_lex("disconnect", "Disconnects", "toggle")
_lex("lock", "Locks it", "toggle")
_lex("unlock", "Unlocks it", "toggle")
_lex("new tab", "Opens a new tab", "create")
_lex("new window", "Opens a new window", "create")
_lex("new folder", "Creates a new folder", "create")
_lex("new message|compose|new email|new mail|write", "Starts writing a new message", "create")
_lex("home", "Goes to the home / start page", "navigate")
_lex("profile|account|my account", "Opens your profile / account", "open")
_lex("notifications|alerts", "Shows your notifications", "open")
_lex("inbox", "Shows your inbox", "navigate")
_lex("mark as read|mark read", "Marks it as read", "toggle")
_lex("mark as unread|mark unread", "Marks it as unread", "toggle")
_lex("flag", "Flags the item", "toggle")
_lex("translate", "Translates the content", "open")
_lex("split pane|split|split view", "Splits the view into two panes", "toggle")
_lex("eject", "Ejects the disk", "destructive")
_lex("quick look", "Previews the selected item without opening it", "open")
_lex("show in finder|reveal in finder|show in enclosing folder", "Shows the item in a Finder window", "open")
_lex("open with", "Lets you choose which app opens the item", "menu")
_lex("move to|move", "Moves the item to another place", "create")
_lex("copy to", "Copies the item to another place", "create")
_lex("tags|edit tags|tag", "Adds or edits tags on the selected item", "menu")
_lex("action|actions|more options|options menu|…|...", "Shows a menu with more options", "menu")
_lex("group|group by", "Changes how items are grouped", "menu")
_lex("view|view options|show view options", "Changes how items are displayed", "menu")
_lex("icon view|icons|as icons", "Shows items as a grid of icons", "toggle")
_lex("list view|list|as list", "Shows items as a list", "toggle")
_lex("column view|columns|as columns", "Shows items in columns", "toggle")
_lex("gallery view|gallery|as gallery", "Shows items as a gallery with a large preview", "toggle")
_lex("sidebar|toggle sidebar|show sidebar|hide sidebar", "Shows or hides the sidebar", "toggle")
_lex("emoji|emoji & symbols", "Opens the emoji picker", "input")
_lex("dictate|dictation|voice", "Starts voice dictation", "input")
_lex("new note", "Creates a new note", "create")
_lex("new document|new file|new text file", "Creates a new document", "create")
_lex("upgrade|upgrade now|go pro|try pro", "Opens an upgrade / purchase offer", "open")

# Verbs for "<Verb> <object>" labels: base form → (third person, effect)
VERBS: dict[str, tuple[str, str]] = {
    "add": ("adds", "create"), "create": ("creates", "create"), "new": ("creates a new", "create"),
    "open": ("opens", "open"), "show": ("shows", "open"), "view": ("shows", "open"), "display": ("shows", "open"),
    "hide": ("hides", "toggle"), "close": ("closes", "dismiss"), "edit": ("edits", "input"),
    "delete": ("deletes", "destructive"), "remove": ("removes", "destructive"), "clear": ("clears", "destructive"),
    "erase": ("erases", "destructive"), "empty": ("empties", "destructive"), "discard": ("discards", "destructive"),
    "export": ("exports", "open"), "import": ("imports", "open"), "save": ("saves", "confirm"),
    "go": ("goes", "navigate"), "find": ("finds", "input"), "search": ("searches", "input"),
    "sort": ("sorts", "select"), "filter": ("filters", "select"), "move": ("moves", "create"),
    "copy": ("copies", "create"), "duplicate": ("duplicates", "create"), "rename": ("renames", "input"),
    "enable": ("turns on", "toggle"), "disable": ("turns off", "toggle"), "turn": ("turns", "toggle"),
    "start": ("starts", "media"), "stop": ("stops", "destructive"), "check": ("checks", "open"),
    "manage": ("opens the settings to manage", "open"), "set": ("sets", "input"), "change": ("changes", "input"),
    "choose": ("lets you choose", "open"), "select": ("selects", "select"), "pick": ("lets you pick", "open"),
    "upload": ("uploads", "open"), "download": ("downloads", "open"), "install": ("installs", "create"),
    "update": ("updates", "create"), "send": ("sends", "create"), "share": ("shares", "share"),
    "invite": ("invites", "share"), "connect": ("connects", "toggle"), "disconnect": ("disconnects", "toggle"),
    "join": ("joins", "navigate"), "leave": ("leaves", "destructive"), "learn": ("shows more about", "info"),
    "read": ("opens", "open"), "play": ("plays", "media"), "pause": ("pauses", "media"), "resume": ("resumes", "media"),
    "print": ("prints", "open"), "reset": ("resets", "destructive"), "restore": ("restores", "create"),
    "eject": ("ejects", "destructive"), "archive": ("archives", "destructive"), "pin": ("pins", "toggle"),
    "unpin": ("unpins", "toggle"), "mark": ("marks", "toggle"), "toggle": ("toggles", "toggle"),
    "expand": ("expands", "toggle"), "collapse": ("collapses", "toggle"), "get": ("gets", "open"),
    "try": ("tries", "navigate"), "reveal": ("reveals", "open"), "quit": ("quits", "destructive"),
    "split": ("splits", "toggle"), "merge": ("merges", "create"), "insert": ("inserts", "create"),
    "format": ("formats", "input"), "upgrade": ("upgrades", "open"), "buy": ("buys", "confirm"),
    "subscribe": ("subscribes to", "toggle"), "follow": ("follows", "toggle"), "like": ("likes", "toggle"),
    "reply": ("replies to", "create"), "attach": ("attaches", "open"), "record": ("records", "media"),
    "zoom": ("zooms", "toggle"), "run": ("runs", "media"), "build": ("builds", "media"), "debug": ("debugs", "media"),
    "commit": ("commits", "create"), "push": ("pushes", "create"), "pull": ("pulls", "create"),
    "deploy": ("deploys", "create"), "refresh": ("refreshes", "navigate"), "reload": ("reloads", "navigate"),
    "sync": ("syncs", "navigate"), "browse": ("lets you browse", "open"), "customize": ("customises", "open"),
    "configure": ("configures", "open"), "allow": ("allows", "confirm"), "deny": ("denies", "dismiss"),
    "accept": ("accepts", "confirm"), "decline": ("declines", "dismiss"), "skip": ("skips", "navigate"),
    "continue": ("continues", "navigate"), "use": ("uses", "select"), "switch": ("switches to", "select"),
    "sign": ("signs", "open"), "log": ("logs", "open"), "lock": ("locks", "toggle"), "unlock": ("unlocks", "toggle"),
    "rotate": ("rotates", "input"), "crop": ("crops", "input"), "convert": ("converts", "create"),
    "translate": ("translates", "open"), "summarize": ("summarises", "create"), "summarise": ("summarises", "create"),
    "generate": ("generates", "create"), "ask": ("asks", "input"), "chat": ("starts a chat with", "open"),
    "call": ("calls", "open"), "message": ("messages", "open"), "email": ("emails", "open"),
    "compose": ("composes", "create"), "write": ("writes", "create"), "post": ("posts", "create"),
    "publish": ("publishes", "create"), "schedule": ("schedules", "create"), "book": ("books", "confirm"),
    "pay": ("pays", "confirm"), "order": ("orders", "confirm"), "apply": ("applies", "confirm"),
    "submit": ("submits", "create"), "verify": ("verifies", "confirm"), "confirm": ("confirms", "confirm"),
    "test": ("tests", "media"), "scan": ("scans", "media"), "capture": ("captures", "media"),
    "take": ("takes", "media"), "make": ("makes", "create"), "bring": ("brings", "window"), "send to": ("sends to", "create"),
    "report": ("reports", "create"), "block": ("blocks", "destructive"), "unblock": ("unblocks", "toggle"),
    "mute": ("mutes", "toggle"), "unmute": ("unmutes", "toggle"), "hide all": ("hides all", "toggle"),
}

# Verbs that also start common noun phrases ("Debug Console", "Search Results", "Print Preview"):
# only read them as a command when an object follows that makes it one.
AMBIGUOUS_VERBS = {
    "debug", "chat", "test", "build", "run", "record", "report", "message", "call", "email", "book", "order", "format",
    "view", "display", "search", "filter", "sort", "post", "play", "set", "check", "update", "start", "stop", "scan",
    "capture", "lock", "mute", "split", "merge", "zoom", "print", "share", "find", "browse", "schedule", "mark",
    "block", "pin", "switch", "use", "go", "make", "take", "read", "write", "log", "sign", "join", "commit", "push",
    "pull", "deploy", "sync", "test", "verify", "translate", "summarize", "summarise", "generate", "ask", "pay",
}
_OBJECT_WORDS = {"the", "a", "an", "all", "selected", "selection", "this", "it", "now", "page", "file", "files", "link",
                 "image", "text", "message", "messages", "item", "items", "folder", "window", "tab", "document",
                 "again", "here", "out", "in", "up", "with", "to", "from", "as", "for", "my", "your", "new", "current"}

_FILENAME = re.compile(r"^[\w@+~.\-]+\.[A-Za-z0-9]{1,8}$")
_CODEY = re.compile(r"[(){}\[\]<>=;\"'`#$|\\]")


def _clean_label(label: str) -> tuple[str, str]:
    """Strip editor decorations: '› README.md M' → ('README.md', 'file'); 'v src' → ('src', 'folder')."""
    s = label.strip()
    kind = ""
    m = re.match(r"^(v|>|›|⌄|˅)\s+(.+)$", s)
    if m:
        s, kind = m.group(2), "folder"
    parts = s.split()
    # git status letters ("U", "M", …) and a tab's close glyph ("X", "×") after a file name
    while len(parts) >= 2 and len(parts[-1]) == 1 and parts[-1] in "UMADRCX×x" and not _FILENAME.match(parts[-1]):
        if not any(_FILENAME.match(p) for p in parts[:-1]):
            break
        parts = parts[:-1]
    s = " ".join(parts)
    if _FILENAME.match(s.replace("...", "")) and not kind:
        kind = "file"
    return s, kind


# The same icon means different things in different kinds of apps.
APP_FAMILIES = {
    "code_editor": ("Code", "Visual Studio Code", "Cursor", "Windsurf", "Xcode", "PyCharm", "IntelliJ IDEA", "WebStorm",
                    "Android Studio", "Zed", "Sublime Text", "Nova", "BBEdit", "CLion", "GoLand", "RustRover"),
    "browser": ("Safari", "Google Chrome", "Chrome", "Chromium", "Firefox", "Arc", "Microsoft Edge", "Brave Browser",
                "Opera", "Orion", "Vivaldi", "Dia", "Zen"),
    "terminal": ("Terminal", "iTerm2", "Warp", "Ghostty", "kitty", "Alacritty", "WezTerm"),
    "file_manager": ("Finder", "Path Finder", "ForkLift"),
    "mail": ("Mail", "Outlook", "Microsoft Outlook", "Spark", "Mimestream", "Airmail"),
    "chat": ("Messages", "Slack", "Discord", "WhatsApp", "Telegram", "Microsoft Teams", "Signal"),
}
_APP_TO_FAMILY = {a.lower(): f for f, apps in APP_FAMILIES.items() for a in apps}

ICON_IN_APP: dict[str, dict[str, tuple[str, str]]] = {
    "code_editor": {
        "play": ("Runs the current file or program (Run / Start Debugging)", "media"),
        "stop": ("Stops the running program or debug session", "destructive"),
        "pause": ("Pauses the program being debugged", "media"),
        "refresh": ("Restarts or refreshes (e.g. restarts the debug session or reloads the view)", "navigate"),
        "split_view": ("Splits the editor so two files show side by side", "toggle"),
        "sidebar": ("Shows or hides a sidebar or panel", "toggle"),
        "search": ("Searches across the files in the project", "open"),
        "close": ("Closes this editor tab or panel", "dismiss"),
        "add": ("Creates a new file, terminal or item here", "create"),
        "new_folder": ("Creates a new folder in the project", "create"),
        "chat": ("Opens the chat / AI assistant panel", "open"),
        "ai": ("Opens the AI assistant", "open"),
        "terminal": ("Opens or switches to a terminal", "open"),
        "settings": ("Opens settings and the Manage menu", "menu"),
        "account": ("Shows your accounts (sign in, sync settings)", "menu"),
        "back": ("Goes back to the previous place you were editing", "navigate"),
        "forward": ("Goes forward to the next place you were editing", "navigate"),
        "fullscreen": ("Maximizes this panel", "toggle"),
        "collapse": ("Collapses all folders or sections here", "toggle"),
    },
    "browser": {
        "back": ("Goes back to the previous web page", "navigate"),
        "forward": ("Goes forward to the next web page", "navigate"),
        "refresh": ("Reloads this web page", "navigate"),
        "add": ("Opens a new tab", "create"),
        "close": ("Closes this tab", "dismiss"),
        "share": ("Shares this page's link (AirDrop, Messages, Mail …)", "share"),
        "bookmark": ("Bookmarks this page", "create"),
        "favorite": ("Bookmarks / favourites this page", "create"),
        "download": ("Shows your downloads", "open"),
        "sidebar": ("Shows or hides the browser sidebar (tabs, bookmarks, reading list)", "toggle"),
        "home": ("Goes to your home page", "navigate"),
        "lock": ("Shows this site's security and connection details", "info"),
        "grid_view": ("Shows all open tabs", "open"),
    },
    "terminal": {
        "add": ("Opens a new terminal tab or window", "create"),
        "close": ("Closes this terminal tab (stops what is running in it)", "dismiss"),
        "split_view": ("Splits the terminal into two panes", "toggle"),
    },
    "file_manager": {
        "back": ("Goes back to the previous folder", "navigate"),
        "forward": ("Goes forward to the next folder", "navigate"),
        "grid_view": ("Shows the files as icons", "toggle"),
        "list_view": ("Shows the files as a list", "toggle"),
        "column_view": ("Shows the files in columns", "toggle"),
        "share": ("Shares the selected files (AirDrop, Mail, Messages …)", "share"),
        "tag": ("Adds a colour tag to the selected files", "toggle"),
        "new_folder": ("Creates a new folder here", "create"),
        "search": ("Searches this Mac or the current folder", "open"),
        "eject": ("Ejects this disk", "destructive"),
    },
    "mail": {
        "reply": ("Replies to the selected message", "create"),
        "forward_message": ("Forwards the selected message", "create"),
        "delete": ("Moves the selected message to the Trash", "destructive"),
        "archive": ("Archives the selected message", "toggle"),
        "flag": ("Flags the selected message", "toggle"),
        "edit": ("Writes a new message", "create"),
        "send": ("Sends this message", "confirm"),
        "attach": ("Attaches a file to this message", "input"),
    },
    "chat": {
        "send": ("Sends your message", "confirm"),
        "attach": ("Attaches a file or photo to your message", "input"),
        "emoji": ("Opens the emoji picker", "input"),
        "edit": ("Starts a new conversation", "create"),
        "phone": ("Starts a call", "open"),
        "camera": ("Starts a video call", "open"),
    },
}


def app_family(app: str) -> str:
    return _APP_TO_FAMILY.get((app or "").strip().lower(), "")


def looks_like_code(label: str) -> bool:
    if len(label) < 6:
        return False
    return len(_CODEY.findall(label)) / len(label) >= 0.08 or "=\"" in label or "def " in label


_DIALOG_HINT = " – a dialog or window opens first to ask for details (that's what the “…” means)"

# macOS menu-bar extras by AX identifier
MENU_EXTRAS = {
    "com.apple.menuextra.wifi": "Opens the Wi-Fi menu: see and join networks, turn Wi-Fi on or off",
    "com.apple.menuextra.battery": "Shows battery level and charging state, with a link to Battery settings",
    "com.apple.menuextra.clock": "Opens Notification Center with your notifications and widgets",
    "com.apple.menuextra.controlcenter": "Opens Control Center (Wi-Fi, Bluetooth, AirDrop, Focus, display brightness, sound, …)",
    "com.apple.menuextra.focusmode": "Opens Focus: turn Do Not Disturb or another Focus mode on or off",
    "com.apple.menuextra.now-playing": "Shows what's playing, with play/pause and skip controls",
    "com.apple.menuextra.siri": "Starts Siri",
    "com.apple.menuextra.spotlight": "Opens Spotlight search",
    "com.apple.menuextra.bluetooth": "Opens the Bluetooth menu: connect devices, turn Bluetooth on or off",
    "com.apple.menuextra.sound": "Changes the volume and the audio output device",
    "com.apple.menuextra.display": "Changes display brightness, Night Shift and screen mirroring",
    "com.apple.menuextra.screenmirroring": "Mirrors or extends your screen to an AirPlay display",
    "com.apple.menuextra.airdrop": "Turns AirDrop on/off and sets who can send you files",
    "com.apple.menuextra.textinput": "Switches the keyboard input source (language/layout) and shows the Keyboard Viewer",
    "com.apple.menuextra.timemachine": "Shows Time Machine backup status and starts a backup",
    "com.apple.menuextra.vpn": "Connects or disconnects a VPN",
    "com.apple.menuextra.user": "Fast user switching: shows other users and the login window",
    "com.apple.menuextra.keyboardbrightness": "Changes the keyboard backlight brightness",
    "com.apple.menuextra.accessibility": "Opens accessibility shortcuts (zoom, VoiceOver, …)",
    "com.apple.menuextra.stagemanager": "Turns Stage Manager on or off",
    "com.apple.menuextra.weather": "Shows the weather forecast",
}
MENU_EXTRA_LABELS = {
    "input menu": MENU_EXTRAS["com.apple.menuextra.textinput"],
    "wi-fi": MENU_EXTRAS["com.apple.menuextra.wifi"],
    "battery": MENU_EXTRAS["com.apple.menuextra.battery"],
    "clock": MENU_EXTRAS["com.apple.menuextra.clock"],
    "control center": MENU_EXTRAS["com.apple.menuextra.controlcenter"],
    "focus": MENU_EXTRAS["com.apple.menuextra.focusmode"],
    "spotlight": MENU_EXTRAS["com.apple.menuextra.spotlight"],
    "siri": MENU_EXTRAS["com.apple.menuextra.siri"],
    "bluetooth": MENU_EXTRAS["com.apple.menuextra.bluetooth"],
    "sound": MENU_EXTRAS["com.apple.menuextra.sound"],
    "now playing": MENU_EXTRAS["com.apple.menuextra.now-playing"],
}

# --------------------------------------------------------------------------- helpers

_ELLIPSIS = re.compile(r"(\.\.\.|…)\s*$")


def norm(label: str) -> str:
    s = label.strip().lower().replace("’", "'").replace("‑", "-")
    s = _ELLIPSIS.sub("", s).strip()
    s = re.sub(r"\s+", " ", s)
    return s.strip(" :")


def _q(s: str) -> str:
    return f"“{s}”"


def _sentence(s: str) -> str:
    s = " ".join(s.split())
    if not s:
        return s
    s = s[0].upper() + s[1:]
    return s if s[-1] in ".!?…)”\"" else s + "."


def _short(s: str, n: int = 60) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _object_text(words: list[str]) -> str:
    """'Edit Tags' → 'tags'; keeps acronyms and proper-looking words."""
    rest = " ".join(words)
    if rest and all(w[:1].isupper() for w in words if w[:1].isalpha()):
        rest = " ".join(w if (w.isupper() and len(w) > 1) else w.lower() for w in words)
    return rest


def from_label(label: str, kind: str = "") -> tuple[str, str, float] | None:
    """Explain a control from its label text alone: (action, effect, confidence) or None."""
    if not label:
        return None
    dialog = bool(_ELLIPSIS.search(label.strip()))
    n = norm(label)
    if not n:
        return None
    hint = _DIALOG_HINT if dialog else ""
    if n in LEXICON:
        act, eff = LEXICON[n]
        if dialog and eff not in ("dismiss",) and not any(w in act for w in ("dialog", "picker", "asks")):
            act = act.split(" (")[0] + hint
        return act, eff, 0.75
    words = label.strip().rstrip(".…").split()
    first = words[0].lower().strip(",:") if words else ""
    two = " ".join(w.lower() for w in words[:2])
    for key, nwords in ((two, 2), (first, 1)):
        if key in VERBS and len(words) > nwords:
            if key in ("sign", "log"):
                return None
            nxt = words[nwords].lower()
            if key in AMBIGUOUS_VERBS and not dialog and nxt not in _OBJECT_WORDS:
                return None  # "Debug Console", "Search Results": a noun phrase, not a command
            verb3, eff = VERBS[key]
            obj = _object_text(words[nwords:])
            return f"{verb3[0].upper() + verb3[1:]} {obj}{hint}", eff, 0.65
    if first in VERBS and len(words) == 1 and (first not in AMBIGUOUS_VERBS or dialog):
        verb3, eff = VERBS[first]
        return f"{verb3[0].upper() + verb3[1:]} it{hint}", eff, 0.6
    return None


def _id_tokens(identifier: str) -> list[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", identifier)
    toks = [t.lower() for t in re.split(r"[^A-Za-z]+", s) if t]
    junk = {"ns", "btn", "button", "icon", "svg", "css", "item", "toolbar", "com", "apple", "view", "control", "ui", "ax", "id"}
    return [t for t in toks if t not in junk and len(t) > 1]


def _url_text(url: str) -> str:
    try:
        u = urlparse(url)
    except ValueError:
        return url
    if u.scheme in ("http", "https"):
        path = u.path if u.path not in ("", "/") else ""
        return _short(u.netloc + path, 70)
    if u.scheme == "mailto":
        return "an email to " + u.path
    return _short(url, 70)


# --------------------------------------------------------------------------- main entry


def infer_all(elements: list[Element]) -> None:
    for e in elements:
        infer(e)


def infer(e: Element) -> None:
    """Fill in ``e.action`` / ``action_source`` / ``confidence`` / ``effect`` / ``notes``."""
    notes: list[str] = list(e.notes)
    result = _explain(e, notes)
    action, source, conf, effect = result
    tooltip = _str_tooltip(e)
    if tooltip and source not in ("accessibility",):
        if action and source != "tooltip":
            notes.insert(0, f"Without the tooltip we'd have guessed: {action}")
        action, source, conf = tooltip, "tooltip", 0.95
        if not effect:
            effect = (from_label(tooltip) or ("", "open", 0))[1]
    elif tooltip:
        notes.insert(0, f"Tooltip: {tooltip}")

    if e.shortcut:
        notes.append(f"Keyboard shortcut: {e.shortcut}")
    if e.value and e.value not in ("not selected",) and e.value not in action and "currently" not in action:
        notes.append(f"Current value: {e.value}")
    if e.url and "Opens " not in action[:6]:
        notes.append(f"Link: {e.url}")
    where = " · ".join(x for x in (e.container, e.section if e.section != e.label else "") if x)
    if where:
        notes.append(f"Located in: {where}")
    if effect == "destructive":
        notes.append("Careful: this removes or stops something and may not be undoable.")
    if e.icon and e.icon not in NEGATIVE_CLASSES:
        what = "Guessed from its icon, which looks like" if source == "icon" else "Icon looks like"
        notes.append(f"{what}: {icon_title(e.icon)} ({e.icon_score:.0%} match)")
    e.action = _sentence(action)
    e.action_source = source
    e.confidence = round(max(0.0, min(1.0, conf)), 2)
    e.effect = effect or "open"
    e.notes = list(dict.fromkeys(n for n in notes if n))


def _str_tooltip(e: Element) -> str:
    h = (e.help or "").strip()
    if not h or norm(h) == norm(e.label or ""):
        return ""
    if len(h) < 4:
        return ""
    return h


def _explain(e: Element, notes: list[str]) -> tuple[str, str, float, str]:
    """(action, source, confidence, effect)"""
    k = e.kind.lower()
    role = e.role.split("/")[0]
    sub = e.role.split("/")[1] if "/" in e.role else ""
    name = e.label or e.near_label
    named = _q(name) if name else ""
    ax = e.source == "ax"

    # ---- window title-bar buttons
    if sub == "AXCloseButton" or k == "close button":
        return f"Closes this {e.app or 'app'} window (you'll be asked first if there are unsaved changes)", "accessibility", 0.95, "window"
    if sub == "AXMinimizeButton" or k == "minimize button":
        return "Minimises the window into the Dock", "accessibility", 0.95, "window"
    if sub == "AXFullScreenButton" or k == "full-screen button":
        return "Makes the window full screen (hold ⌥ Option while clicking to zoom it instead)", "accessibility", 0.95, "window"
    if sub == "AXZoomButton" or k == "zoom button":
        return "Zooms the window to fill the screen (or back to its previous size)", "accessibility", 0.9, "window"

    # ---- menu bar
    if role == "AXMenuBarItem" and sub != "AXMenuExtra":
        if e.label == "Apple":
            return ("Opens the Apple menu (About This Mac, System Settings, App Store, Force Quit, Sleep, Restart, Shut Down)",
                    "accessibility", 0.95, "menu")
        items = [i.split("  ")[0] for i in e.menu_items if "(disabled)" not in i and i.strip() != "—"][:3]
        if e.label and e.label == e.app:
            return f"Opens the {e.app} app menu (About, Settings, Hide, Quit …)", "accessibility", 0.9, "menu"
        if items:
            more = ", …" if len(e.menu_items) > 3 else ""
            return f"Opens the {named} menu ({', '.join(items)}{more})", "accessibility", 0.9, "menu"
        return f"Opens the {named or 'app'} menu", "accessibility", 0.85, "menu"
    if "menu bar extra" in k or sub == "AXMenuExtra" or (e.context == "menubar" and role in ("AXButton", "AXGroup", "AXMenuBarItem")):
        if e.identifier.split(" ")[0] in MENU_EXTRAS:
            return MENU_EXTRAS[e.identifier.split(" ")[0]], "context", 0.9, "menu"
        base = norm(e.label).split(",")[0].strip()
        if base in MENU_EXTRA_LABELS:
            return MENU_EXTRA_LABELS[base], "context", 0.85, "menu"
        if e.label:
            return f"Opens the menu-bar menu of {_q(e.label)}", "context", 0.7, "menu"
        if e.icon and e.icon in ICON_CLASSES:
            return f"Opens a menu-bar menu ({ICON_CLASSES[e.icon].action.lower()})", "icon", 0.45, "menu"
        return "Opens this menu-bar item's menu (the app doesn't name it)", "fallback", 0.4, "menu"

    # ---- menu items
    if role == "AXMenuItem":
        if e.menu_items:
            return f"Opens the {named} submenu", "accessibility", 0.9, "menu"
        lab = from_label(e.label or "")
        base = lab[0] if lab else f"Runs the {named} command"
        return base, "accessibility" if not lab else "label", 0.85 if lab else 0.8, lab[1] if lab else "open"

    # ---- Dock
    if role == "AXDockItem" or "(dock)" in k or k == "dock item":
        if sub == "AXApplicationDockItem" or k == "app (dock)":
            if e.running:
                return f"Switches to {e.label} (it's already open)", "accessibility", 0.95, "app"
            return f"Opens (launches) {e.label}", "accessibility", 0.9, "app"
        if sub == "AXTrashDockItem":
            return "Opens the Trash", "accessibility", 0.95, "open"
        if sub == "AXFolderDockItem":
            return f"Shows the contents of the {e.label} folder as a stack", "accessibility", 0.9, "open"
        if sub == "AXMinimizedWindowDockItem":
            return f"Restores the minimised window {named}", "accessibility", 0.9, "window"
        if sub == "AXURLDockItem":
            return f"Opens the link {named}", "accessibility", 0.85, "link"
        return f"Opens {named or 'this Dock item'}", "accessibility", 0.8, "open"

    # ---- toggles
    if any(s in k for s in ("checkbox", "switch", "toggle")):
        what = named or "this option"
        ctx = f" – in {e.window_title}" if e.window_title and e.window_title != name else ""
        if e.value == "on":
            return f"Turns {what} off (it is currently on){ctx}", "accessibility", 0.9, "toggle"
        if e.value == "off":
            return f"Turns {what} on (it is currently off){ctx}", "accessibility", 0.9, "toggle"
        if e.value == "mixed":
            return f"Turns {what} fully on or off (it is currently partly on){ctx}", "accessibility", 0.85, "toggle"
        return f"Turns {what} on or off{ctx}", "accessibility" if ax else "fallback", 0.75 if ax else 0.4, "toggle"

    # ---- choices
    if "radio" in k:
        if e.value == "selected":
            return f"Chooses {named or 'this option'} – it is already the selected option", "accessibility", 0.9, "select"
        return f"Chooses {named or 'this option'} (and deselects the other options in its group)", "accessibility", 0.85, "select"
    if k == "tab" or sub == "AXTabButton":
        if e.value == "selected":
            return f"Shows the {named} tab – it is already the current tab", "accessibility", 0.9, "select"
        return f"Switches to the {named or 'this'} tab", "accessibility", 0.85, "select"
    if k == "segment":
        lab = from_label(name)
        if lab and lab[1] == "toggle":
            act = lab[0]
        else:
            act = f"Switches to {named or 'this option'}"
        if e.value == "selected":
            return f"{act} – it is the current choice", "accessibility", 0.85, "select"
        return act, "accessibility" if not lab else "label", 0.8, "select"

    # ---- menus & lists
    if "pop-up" in k or "combo box" in k:
        what = named or "a value"
        cur = f"; currently {_q(e.value)}" if e.value and e.value != name else ""
        if not name and e.value:
            what, cur = "an option", f"; currently {_q(e.value)}"
        opts = [i.split("  ")[0] for i in e.menu_items][:4]
        more = f" Options: {', '.join(opts)}{', …' if len(e.menu_items) > 4 else ''}." if opts else ""
        if "combo" in k:
            return f"Lets you type or pick {what}{cur}.{more}", "accessibility", 0.85, "input"
        return f"Opens a list to choose {what}{cur}.{more}", "accessibility" if ax else "fallback", 0.85 if ax else 0.5, "menu"
    if k == "menu button" or role == "AXMenuButton":
        lab = from_label(e.label or "")
        if lab and lab[1] == "menu":
            return lab[0], "label", 0.8, "menu"
        return f"Opens the {named + ' ' if named else ''}menu".replace("  ", " "), "accessibility", 0.8, "menu"
    if k == "sort button" or sub == "AXSortButton":
        return f"Sorts the list by {named or 'this column'} (click again to reverse the order)", "accessibility", 0.9, "select"
    if "disclosure" in k:
        if e.value == "expanded" or e.expanded is True:
            return f"Collapses {named or 'this section'} to hide its contents", "accessibility", 0.9, "toggle"
        return f"Expands {named or 'this section'} to show its contents", "accessibility", 0.85, "toggle"

    # ---- inputs
    if "password" in k:
        return f"Puts the cursor in the password field{' for ' + named if named else ''} so you can type (characters stay hidden)", "accessibility", 0.9, "input"
    if "search field" in k or sub == "AXSearchField":
        scope = f" in {e.app}" if e.app else ""
        return f"Lets you type a search{scope}; results appear as you type or when you press Return", "accessibility", 0.9, "input"
    if "text field" in k or "text area" in k or k in ("date field", "time field"):
        what = f" {named}" if named else ""
        if k in ("date field", "time field"):
            return f"Lets you edit the {k.split()[0]}{what}", "accessibility", 0.85, "input"
        multi = "text area" in k
        src = "accessibility" if ax else "image"
        return (f"Puts the text cursor in the{what} {'text area' if multi else 'field'} so you can type",
                src, 0.85 if ax else 0.5, "input")
    if "slider" in k:
        now = f" (now {e.value})" if e.value else ""
        return f"Drag to change {named or 'the value'}{now}; clicking the track jumps to that spot", "accessibility", 0.9, "input"
    if "stepper" in k:
        return f"Increases or decreases {named or 'the value'} by one step", "accessibility", 0.85, "input"
    if k == "color well":
        return "Opens the colour picker to choose a colour", "accessibility", 0.9, "open"

    # ---- links
    if k == "link" or role == "AXLink" or k.startswith("link"):
        if e.url:
            return f"Opens {named + ' → ' if named else ''}{_url_text(e.url)}", "accessibility", 0.9, "link"
        return f"Opens the link {named}".rstrip(), "accessibility" if ax else "image", 0.75 if ax else 0.5, "link"

    # ---- rows
    if k == "row" or role == "AXRow":
        return _row_action(e, named), "context", 0.75, "select"

    # ---- editor / file-tree text (common in IDEs and web apps that expose no accessibility)
    clean, fkind = _clean_label(e.label or e.near_label or "")
    if fkind and e.source == "vision" and e.label and clean != e.label:
        e.label = clean  # drop the folder chevron / git status letter read by OCR
    if fkind == "folder":
        return f"Expands or collapses the folder {_q(clean)} in the file tree", "label", 0.55 if ax else 0.45, "toggle"
    if fkind == "file":
        return f"Opens the file {_q(clean)}", "label", 0.6 if ax else 0.5, "open"
    if e.label and looks_like_code(e.label):
        return ("This is text inside an editor or document – clicking places the text cursor there (probably not a button)",
                "label", 0.3, "input")
    if e.label and re.fullmatch(r"[\d\s:.,%/+-]+", e.label):
        return f"Clickable item showing {_q(e.label)} (no other clue to what it does)", "label", 0.25, "open"

    # ---- buttons & generic clickables: label words → identifier → icon → fallback
    in_dialog = e.container == "dialog"
    lab = from_label(e.label or "")
    if lab:
        act, eff, conf = lab
        if in_dialog and eff in ("confirm", "dismiss"):
            act = act.replace("(closes the dialog if this is one)", "and closes the dialog")
        return act, "label", conf if ax else conf - 0.15, eff
    if e.identifier:
        toks = _id_tokens(e.identifier)
        for i in range(len(toks)):
            for span in (2, 1):
                key = " ".join(toks[i : i + span])
                if len(key) > 2 and key in LEXICON:
                    act, eff = LEXICON[key]
                    notes.append(f"Developer identifier: {e.identifier}")
                    return act, "identifier", 0.55, eff
    if e.icon:
        if e.icon in ICON_CLASSES:
            ic = ICON_CLASSES[e.icon]
            conf = 0.35 + 0.4 * e.icon_score
            prefix = f"{named + ': ' if named else ''}"
            family = app_family(e.app)
            special = ICON_IN_APP.get(family, {}).get(e.icon)
            if special:
                notes.append(f"Read as a {family.replace('_', ' ')} control because it is in {e.app}")
                return f"{prefix}{special[0]}", "icon", conf + 0.05, special[1]
            return f"{prefix}{ic.action}", "icon", conf, ic.effect
        if e.icon == "app_icon":
            return f"Selects or opens the app{' ' + named if named else ''} (it's an app icon)", "icon", 0.45, "open"
        if e.icon == "file_icon":
            return f"Selects {named or 'this file or folder'}; double-click opens it", "icon", 0.5, "select"
        if e.icon == "dot":
            return "A status / colour dot – usually selects a tag, colour or filter", "icon", 0.3, "select"
    if e.label:
        # A noun label ("Downloads", "Projects", "Billing"): it opens or shows that thing.
        where = {"sidebar": "Shows", "toolbar": "Opens", "tabs": "Switches to"}.get(e.container, "Opens")
        conf = 0.5 if ax else 0.4
        if e.source == "vision" and len(e.label) > 40:
            return f"Opens or selects the item {_q(_short(e.label, 50))}", "label", 0.3, "open"
        return f"{where} {_q(e.label)}", "label", conf, "open"
    if e.near_label:
        return f"Acts on {_q(e.near_label)} (the text next to it)", "context", 0.35, "open"
    if e.source == "vision":
        return "A clickable control the detectors found, with no label or recognisable icon", "fallback", 0.2, "open"
    return f"Clickable {e.kind}; the app doesn't say what it does", "fallback", 0.25, "open"


def _row_action(e: Element, named: str) -> str:
    app = e.app
    label = e.label
    if e.container == "sidebar" or e.section.lower() in ("sidebar", "source list"):
        if app == "System Settings":
            return f"Opens the {label} settings pane"
        if app == "Finder":
            return f"Shows the contents of {label} in this Finder window"
        if app == "Mail":
            return f"Shows the {label} mailbox"
        if app in ("Notes", "Reminders"):
            return f"Shows the {label} folder/list"
        return f"Shows {named or 'this item'} in the main area"
    if app == "Finder":
        return f"Selects {named or 'this item'}; double-click opens it"
    if app == "Activity Monitor":
        return f"Selects the process {named}; then use the ⓧ button to quit it or ⓘ to inspect it"
    sel = " (it is already selected)" if e.value == "selected" else ""
    return f"Selects the row {named}{sel}; double-clicking usually opens it" if named else "Selects this row"
