# WorkAgent: what can I click on this screen, and what will it do?

WorkAgent runs quietly in the background (a viewfinder icon in the menu bar). It does two things:

- Press **⌘⇧C** to call its cursor and tell it what to do. See [Give it a task](#give-it-a-task-computer-use-with-a-local-model).
- Press **⌘⇧Space** to find out what everything on the screen does.

For the second one it:

1. screenshots the display your mouse is on,
2. finds every element you can interact with using the mouse (buttons, links, text fields, checkboxes, tabs, menus, Dock items, icons...),
3. recognises icons with an image classifier (gear = settings, trash = delete, ▶ = run/play, ...),
4. works out **what happens if you click each one**, and
5. opens the WorkAgent window: the screenshot with a box around every element. Click a box to see what it does and where it is.

Everything runs on your Mac. Nothing leaves the machine unless you press **Explain with Claude** (optional, see below).

## How it detects elements

| Source | What it gives | Good at |
| --- | --- | --- |
| **macOS Accessibility API** (solid boxes) | exact frames + real labels from each app's accessibility tree | native apps, menus, menu-bar extras, Dock, Safari/Chrome web pages |
| **[OmniParser v2](https://huggingface.co/microsoft/OmniParser-v2.0)** icon detector (YOLOv8) | "interactable region" boxes from pixels | web-style UIs, icons |
| **[MacPaw Screen2AX](https://huggingface.co/macpaw-research/yolov11l-ui-elements-detection)** detector (YOLO11, trained on macOS apps) | buttons / links / text fields / disclosure triangles from pixels | native macOS controls |
| **Apple Vision OCR** | text used to label vision boxes | labels |

The two vision models run as an ensemble. A box both models agree on is kept even at low confidence, and a box only one model sees must pass that model's stricter threshold. Vision boxes (dashed in the window) are dropped when they:
- duplicate an accessibility element,
- enclose a group of them, or
- sit on plain non-clickable text.

Vision fills in what the accessibility tree misses: Electron apps, canvases, games, remote desktops, custom-drawn UI.

Box colours: blue = buttons, checkboxes, tabs; green = text inputs; purple = links; teal = menus and Dock; amber = rows; pink = sliders and other controls; orange dashed = found only in the image.

## How it decides what a click does

Every element gets a one-sentence answer ("Saves the document", "Turns Wi-Fi off (it is currently on)", "Opens the “File” menu (New Text File, New File…, New Window, …)") plus a confidence and the source it came from. The rules are tried from the most to the least reliable, and the first one that applies wins:

1. **The app's own tooltip** (accessibility help text). Developers write these to say exactly what a control does.
2. **Accessibility role and state.** Window buttons, menus (with their real contents and shortcuts), menu-bar extras (Wi-Fi, Battery, Control Center...), Dock items (running or not), checkboxes and switches (with their current state), pop-ups (current value and options), sliders, tabs, links (with their URL), table rows, Finder and System Settings sidebars.
3. **The words on it.** A lexicon of ~150 common commands (Save, Share, Move to Trash, Export…) plus verb rules; a trailing "…" means a dialog asks for details first. Buttons like "Delete" or "Empty Trash" are flagged as destructive.
4. **The developer's identifier** for the control (AXIdentifier / DOM id), when the label says nothing.
5. **The icon** (image classification, below). The meaning depends on the app: ▶ in VS Code or Xcode runs the program, but plays media in Music; ← in a browser goes to the previous web page, but in Finder to the previous folder.
6. **Where it is.** Text next to the control (the "Dark mode" label left of a switch), the window and the container (toolbar, sidebar, dialog).

Text-field contents are never read by the overlay (a task reads back a one-line field it has just filled in, and the text shown in the app it works in). Elements that are really text in an editor are marked "probably not a button".

## Icon recognition

Unlabeled icons are classified with [MobileCLIP2-S2](https://huggingface.co/timm/MobileCLIP2-S2-OpenCLIP), an image-embedding model. It doesn't use text prompts: WorkAgent renders a gallery of ~3,900 reference images (SF Symbols for ~95 icon meanings in several weights and colours, plus real app icons, file icons and colour dots as "not a button" classes) and labels each icon by its nearest neighbours. Icons are only accepted when the match is clear; ambiguous pairs (back vs. forward, expand vs. collapse) are checked with a mirrored copy. On an M-series GPU this takes about 0.05–0.3 s per capture. The gallery is built once (about 20 s) and cached in `~/.cache/workagent/`.

## Explain with Claude (optional)

The local rules are fast and private but can only guess when an app gives no clues. **Explain with Claude** in the window's toolbar sends the annotated screenshot and the element list to Claude Opus 5.5, which writes one sentence per element and a summary of the screen. Its answers appear next to WorkAgent's own and are saved as `claude.json` in the capture folder. Nothing is sent until you press the button. Refusal fallbacks are enabled: if the request is declined for policy reasons, the API retries it on its default fallback model.

Set up credentials once, either way:

```bash
brew install anthropics/tap/ant   # Anthropic's CLI
ant auth login                    # sign in to the Claude Console in your browser
```

Or paste an API key from the Claude Console into WorkAgent's **Settings** (it is stored in your login Keychain), or set `ANTHROPIC_API_KEY`. Usage is billed to your Console organization.

## Give it a task (computer use with a local model)

WorkAgent can also *do* things. Tell it what you want; a local model in [Ollama](https://ollama.com) plans the steps and WorkAgent carries them out:

```bash
uv run workagent --do "open the latest mrbeast video"
```

Or, while WorkAgent runs in the menu bar, press **⌘⇧C** (or choose **Give WorkAgent a Task…**). The WorkAgent cursor appears in the middle of the lower half of the screen and unfolds into a chat. Type what you want and press Return: the chat folds back into the cursor, which goes off to do it.

| While the chat is open | |
| --- | --- |
| Return | start |
| ⇧Return | new line |
| Esc, or ⌘⇧C again | close it |
| click somewhere else | close it, but keep what you typed for next time |

**⌘⇧.** stops a running task at any time, and so does ⌘⇧C.

**It never uses your mouse pointer.** Clicks go straight to the button or link through the accessibility system, and keys go only to the app being worked in. The WorkAgent cursor just shows you what is happening. You can keep working in another app or Space meanwhile. The chat takes the keyboard only while it is open, and the app you were in stays in front.

### Choose a cursor

Open the WorkAgent window and click **Cursor** in the toolbar (or **Choose Cursor…** in the menu-bar menu). Your choice applies at once and is kept in `~/Library/Application Support/WorkAgent/preferences.json`.

| Design | Shape | Look |
| --- | --- | --- |
| **Leaf** (default) | rounded arrowhead | light green, soft glow |
| **Ember** | drop of fire | orange with a hot core; sways the most |
| **Neon** | sharp swept wing | dark glass with a cyan-to-magenta edge |
| **Airmail** | paper plane | white paper; the chat is an airmail letter, and it crumples into a ball while it thinks |
| **Arcade** | pixel arrow | yellow pixels, including every step of the animation |

To add one, add an entry to `DESIGNS` in `ui/cursors.js` (an outline whose tip is at 0,0, and its paint) and a block of colours in `ui/cursors.css`. The chat, the thinking ball and the animations between them follow from the outline.

How it works:

1. **Plan.** The model turns the request into the shortest list of steps, through LangChain: `open_app`, `open_file`, `menu`, `search`, `open_url`, `click`, `type`, `press`, `scroll`, `look` or `ask_user`.
2. **Carry out.** WorkAgent finds what each step describes ("Videos tab", "first video in the list", "File > Export") among the live controls of the app. The model is only asked when several things fit, or when things must be compared ("cheapest", "best rated").
3. **Check.** At the end the model compares the screen with the request. If something is missing or a step failed, it plans again from what is on the screen now. A question ("calculate 847 times 23") gets its answer read from the screen.

Nothing is written for particular requests or sites: lists are recognised by their structure, and prices, dates and ratings by standing next to an item. The one table of sites is a shortcut to the search pages of a few big ones (`SEARCH` in `control.py`); other sites are searched through Google.

Apps that expose no controls are read with the detection models from a screenshot instead. That needs the Screen Recording permission; everything else needs only Accessibility.

**Model.** By default it uses an installed Gemma that can see and call tools (e.g. `gemma4:12b-it-q4_K_M`); choose another with `--model`. The model runs on your Mac: nothing on your screen is sent to an AI service.

**What it won't do on its own.** These rules are in the code, not just in the prompt, because a web page can contain text that tries to steer the model:
- It asks before clicks and menu commands that look consequential (buy, add to cart, send, post, delete, subscribe, install…), before sending a message, before typing into a terminal, before opening a program or script, and before closing or quitting.
- It never types into password fields; it asks you to.
- It works in its own browser tab instead of navigating in one you had open (unless your request is about "this page").
- It stops after 30 steps (`--max-steps`), or when the same step has failed twice on the same screen, and tells you so.

The checks for consequential clicks go by the control's label, so they can miss an unusual one. Keep an eye on it.

**Limits.** Browsers don't build a new tab's contents while their window is completely covered; WorkAgent then asks you to bring it back into view. "Cheapest" compares only the items that show a price on that page. A 12B model still misunderstands some requests.

Each run is saved in `~/Pictures/WorkAgent/agent/<date_time>/` (last 20): `run.jsonl` has every step, `after-NN.txt` what was on the screen, `asked-NN.txt` what the model had to choose from.

**Speed.** Typically 10–40 s per request with the 12B model on an M5 with 16 GB; more than half of that is the model. It is faster when the Mac has free memory: a 12B model needs about 8 GB.

## Setup (one time)

Requirements: macOS on Apple Silicon (Intel works on CPU), [uv](https://docs.astral.sh/uv/).

```bash
cd ~/Developer/Projects/WorkAgent
uv sync
```

### Permissions

macOS grants these to the **app you launch WorkAgent from** (Terminal, iTerm, VS Code, Ghostty...), not to Python. On the first run, macOS shows the prompts. You can also enable them under **System Settings → Privacy & Security**:

| Permission | Needed for | After enabling |
| --- | --- | --- |
| **Screen & System Audio Recording** | taking the screenshot. Without it, you only get the wallpaper. | **Quit and reopen** that terminal app |
| **Accessibility** | exact boxes + labels from the accessibility tree (strongly recommended) | takes effect immediately |

The hotkey itself needs **no** permission. It uses the same system API that apps use for global shortcuts, and it swallows the keystroke, so Chrome won't also open DevTools.

## Run

```bash
uv run workagent
```

The first run downloads the detector and icon models (~500 MB, cached in `~/.cache/huggingface`). Wait for `Models ready`, then press **⌘⇧Space** anywhere to capture. Results appear in about 1–2 s.

To keep it running after you close the terminal:

```bash
nohup uv run workagent > ~/Library/Logs/workagent.log 2>&1 &
```

Quit it from the menu-bar icon → **Quit WorkAgent** (or Ctrl-C in the terminal).

Menu-bar icon menu:
- **Give WorkAgent a Task…**: calls the cursor
- **Choose Cursor…**
- **Capture Screen**
- **Capture in 3 Seconds**: lets you open a menu or popover first. Hotkeys don't fire while a menu is open.
- **Open WorkAgent**: the window with your captures
- **Open Captures Folder**
- **Quit WorkAgent**

### The WorkAgent window

It opens on **Captures**: your recent captures, named after the app that was in front. If a permission is missing or the models are still loading, it says so there. The window hides itself before every capture, so it never appears in the screenshot.

- **Screenshot (left).** Hover a box to see what it does; click it to select it. Everything else dims so the element stands out. Scroll to pan; pinch or ⌘-scroll to zoom. The controls in the corner hide the boxes and set the zoom (100% is the size things have on screen).
- **List (right).** Every element and what clicking it does. Search ("save", "wifi", "settings"...), show one type only, and step through with ↑ and ↓. The small outline next to each name is its box on the screenshot: same colour, dashed if found only in the image.
- **Details (below the list).** For the selected element:
  - its name, type and app, with a close-up;
  - **what happens if you click it**, how sure WorkAgent is and what it based that on, with a warning if it removes or stops something;
  - tooltip, current state, keyboard shortcut and link, and for menus and pop-ups the full list of items;
  - **Details**: confidence, recognised icon, where it is, exact position and size;
  - the click point in whole screen points, with **Copy** and **Copy JSON** (which has the exact values).
- **Toolbar.** Captures, **Capture**, capture in 3 seconds (timer), **Explain with Claude**, Cursor, Settings.

| Key | Does |
| --- | --- |
| ↑ / ↓ | previous / next element |
| ⌘C or Return | copy the selected element's click point `x, y` |
| double-click a box | copy its click point |
| ⌘F | search |
| B | show / hide boxes |
| ⌘+ / ⌘− / ⌘0 | zoom in / out / fit |
| Esc | clear the selection, then close the window |

### Saved files

Each capture is saved to `~/Pictures/WorkAgent/<date_time>/`. The last 20 are kept; change this with `--keep`.

- `screenshot.png`: the raw screenshot (plus `thumb.jpg` for the recent-captures list)
- `annotated.png`: the edited screenshot with numbered boxes
- `elements.json`: every element with `id`, `kind`, `name`, `source`, `app`, `center`, `bbox` (screen points) and `image_bbox_px` (pixels in `screenshot.png`), plus what clicking it does: `action`, `action_source`, `confidence`, `effect` (open, toggle, destructive, ...), and when known `help`, `value`, `url`, `shortcut`, `menu_items`, `icon`, `notes`
- `claude.json`: Claude's descriptions, if you pressed **Explain with Claude**

### About the coordinates

Coordinates are **macOS global screen points**: the origin is the top-left of the main display, and y grows downward. This is the coordinate space used by `CGEvent`, `pyautogui`, `cliclick`, and AppleScript. A Retina screenshot has 2 pixels per point, so `image_bbox_px` is the box scaled ×2. For example, to click element #12 at `845, 412`:

```bash
cliclick c:845,412            # brew install cliclick
```
```python
import pyautogui; pyautogui.click(845, 412)
```

## Options

```text
uv run workagent --help

--hotkey "cmd+shift+space" captures the screen; any modifiers + key, e.g. "ctrl+alt+u", "cmd+shift+f8"
--no-ax / --no-vision / --no-ocr      turn a detection source off
--no-icons                 skip icon classification
--models omniparser,macpaw  which detectors to ensemble (default: both)
--imgsz 1280               detector input size (bigger = small icons found better, slower)
--device auto|mps|cpu
--ax-timeout 3.0           time budget for the accessibility scan
--web-ax browsers|all|off  ask Chromium browsers (default) / also Electron apps / nothing to expose
                           their web accessibility tree. 'all' can flip apps like VS Code into
                           screen-reader mode, so it is off by default.
--out DIR  --keep N        where/how many captures to keep
--now                      also capture once right after startup
--do "REQUEST"             carry out one request with a local model, then exit
--model NAME               Ollama model for that (default: an installed Gemma with vision and tools)
--max-steps 30             step limit
--task-hotkey / --stop-hotkey   call the cursor / stop it; default "cmd+shift+c" / "cmd+shift+."
--image file.png           analyze an existing screenshot (vision only) and open it in the window
```

## Troubleshooting

- **Screenshot shows only the wallpaper:** Screen Recording isn't granted to your terminal app, or the app wasn't restarted after granting it.
- **Only dashed (vision) boxes:** Accessibility isn't granted. The window's Captures screen and the terminal say so.
- **"Explain with Claude" says no credentials:** run `ant auth login` or add an API key in Settings. Errors (no credits, rate limit) appear as a message in the window.
- **"already registered as a global shortcut":** another app owns ⌘⇧C or ⌘⇧Space. Pick another one with `--task-hotkey` or `--hotkey`.
- **Chrome web content has few accessibility boxes on the first capture:** WorkAgent asks Chrome to build its accessibility tree (`AXEnhancedUserInterface`). This happens asynchronously, so the next capture has it. Use `--web-ax off` if you'd rather not touch Chrome.

## Licenses

The two YOLO detector weights and `ultralytics` are **AGPL-3.0**. This is fine for personal or local use, but read the AGPL before distributing WorkAgent or offering it as a network service.

The MobileCLIP2 icon model is under Apple's **ML Research Model license (`apple-amlr`)**, which allows research use only. For any commercial use, turn it off with `--no-icons` (or swap in another embedding model in `icons.py`).

## Development

```bash
uv run pytest -q
```

Code map (`src/workagent/`):
- `app.py`: menu-bar app, hotkey → capture → window, Claude requests
- `webui.py` + `ui/`: the WorkAgent window (native window and toolbar hosting an HTML interface)
- `hotkey.py`: Carbon global hotkeys
- `screen.py`: displays, window list, screenshot
- `accessibility.py`: AX tree walk, occlusion, element metadata (state, tooltip, menus, shortcuts)
- `vision.py`: YOLO ensemble + OCR
- `merge.py`: fusion/dedup, text labels, labels next to controls, which window owns each box
- `icons.py`: icon classification (MobileCLIP2 + rendered SF Symbol gallery)
- `actions.py`: what clicking each element does
- `claude.py`: optional Explain with Claude
- `agent.py`: computer use: plan → carry out → check, finding what a step describes, the safety rules
- `control.py`: acts on apps without the mouse pointer: clicks, keys, menus, files, opening apps and addresses
- `overlay.py` + `ui/cursor.*`: the WorkAgent cursor and its chat on the real screen
- `ui/cursors.*`: the cursor designs and the engine that draws and animates them (overlay and window share it)
- `runner.py`: runs a task inside the app (calling the cursor, stop shortcut, questions to you)
- `render.py`: annotated PNG, JSON, recent captures
