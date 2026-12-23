"""The agent on a simulated Mac with a scripted model: nothing here acts on a real app or calls Ollama."""

from collections import Counter
from types import SimpleNamespace

import threading
import pytest

from workagent import agent as ag
from workagent import control
from workagent.accessibility import AppView
from workagent.agent import Check, Pick, Plan, Step
from workagent.elements import Display, Element

DISPLAY = Display(1, 0, 0, 1000, 650, 1.0, "test")
YT = "https://www.youtube.com"


def el(kind="button", label="", x=100, y=100, **kw):
    kw.setdefault("source", "ax")
    kw.setdefault("app", "Google Chrome")
    kw.setdefault("container", "web page")
    kw.setdefault("in_web", True)
    return Element(x, y, 80, 20, kind=kind, label=label, **kw)


def S(do, where="", text=""):
    return Step(do=do, where=where, text=text)


def page(title, url, *elements):
    filler = [el("button", f"Header {i}", x=i * 100, y=0) for i in range(4)]
    return AppView(7, "Google Chrome", f"{title} - Google Chrome", url, 1, (0, 0, 1000, 650), [*filler, *elements])


def videos(*titles):
    return [el("link", t, x=100 + 200 * i, y=300, url=f"{YT}/watch?v={i}") for i, t in enumerate(titles)]


SITE = {
    f"{YT}/results?search_query=mrbeast": page(
        "mrbeast - YouTube", f"{YT}/results?search_query=mrbeast",
        el("search field", "Search"), el("link", "MrBeast Verified @MrBeast 532M subscribers", y=100, url=f"{YT}/@MrBeast"),
        el("link", "MrBeast", y=350, url=f"{YT}/@MrBeast"), el("link", "MrBeast Gaming", y=400, url=f"{YT}/@MrBeastGaming"),
        *videos("Old hit by MrBeast", "Another", "One more old video", "Yet another old video", "The oldest video here")),
    f"{YT}/@MrBeast": page("MrBeast - YouTube", f"{YT}/@MrBeast", el("tab", "Home", value="selected"), el("tab", "Videos", x=200, url=f"{YT}/@MrBeast/videos")),
    f"{YT}/@MrBeast/videos": page("MrBeast - YouTube", f"{YT}/@MrBeast/videos", el("link", "Sign up", y=200, url=f"{YT}/premium"), *videos("Newest video", "The second newest video", "The third newest video", "The fourth newest video", "The fifth newest video")),
    f"{YT}/watch?v=0": page("Newest video - YouTube", f"{YT}/watch?v=0", el("button", "Pause")),
}


class FakeMac:
    def __init__(self, site=SITE, front=("Code", 5)):
        self.site, self.now, self.did, self._front = site, AppView(front[1], front[0], front[0], "", 1, (0, 0, 9, 9), []), [], front

    def front(self): return self._front
    def look(self, pid, display): return self.now
    def title(self, pid): return self.now.title
    def focused(self, view): return None

    def open_url(self, url):
        self.did.append(("open", url))
        self.now = self.site[url]
        return 7

    def open_app(self, name):
        self.did.append(("app", name))
        return name, 7

    def press(self, e, view, kind="single"):
        self.did.append(("press", e.name))
        self.now = self.site.get(e.url, self.now)
        for v in (self.now,):
            v.pid = 7

    menu_bar = {"File > New Folder": True, "File > Move to Trash": True}
    files = []

    def menus(self, pid): return ["Apple", "File"]
    def find_files(self, what): return self.files
    def open_path(self, path): self.did.append(("file", path.name)); return 7
    def run_menu(self, ref): self.did.append(("menu", ref)); return True
    def set_slider(self, e, text): self.did.append(("slider", e.name, text)); return True

    def menu_command(self, pid, path):
        name = " > ".join(path)
        return (name, name, []) if name in self.menu_bar else (None, path[0], ["New Folder", "Move to Trash"])

    def focus(self, e): return True
    def reveal(self, e, view): pass
    def set_text(self, e, text): self.did.append(("set", e.name, text)); return True
    def type_keys(self, pid, text): self.did.append(("keys", text))
    def key(self, pid, spec): self.did.append(("key", spec))
    def scroll(self, view, direction): self.did.append(("scroll", direction))


class FakeCursor:
    def __getattr__(self, name):
        return lambda *a, **k: None


@pytest.fixture
def rig(tmp_path):
    def run(plans, request="open the latest mrbeast video", mac=None, checks=(True,), pick=0, allow=True, answer=""):
        r = SimpleNamespace(mac=mac or FakeMac(), asked=[], prompts=[], calls=Counter())
        plans, checks, answers = [Plan(steps=p) for p in plans], list(checks), [answer] if isinstance(answer, str) else list(answer)

        def ask_model(self, schema, system, text, image=""):
            r.calls[schema.__name__] += 1
            r.prompts.append(text)
            if schema is Plan:
                return plans.pop(0) if plans else Plan(steps=[])
            if schema is Pick:
                return Pick(element=pick(text) if callable(pick) else pick)
            done = checks.pop(0) if len(checks) > 1 else checks[0]
            answer = answers.pop(0) if answers else ""
            return Check(page_type="other", missing="nothing" if done else "click the channel", done=done, answer=answer)

        r.agent = type("A", (ag.Agent,), {"ask_model": ask_model})(
            r.mac, FakeCursor(), lambda what, why: r.asked.append(what) or allow, lambda q: "yes", tmp_path, log=lambda m: None, patience=0.02)
        r.out = r.agent.run(request, DISPLAY)
        return r

    return run


# ----------------------------------------------------------------------------- the whole request


def test_opens_the_latest_video_with_one_plan_and_no_other_questions(rig):
    r = rig([[S("open_url", "google", "google.com"), S("search", "youtube", "mrbeast"), S("click", "MrBeast channel"), S("click", "Videos tab"),
              S("click", "first video in the list")]])
    assert r.out.ok and r.mac.now.title.startswith("Newest video")
    assert r.mac.did == [("open", f"{YT}/results?search_query=mrbeast"), ("press", "MrBeast Verified @MrBeast 532M subscribers"),
                         ("press", "Videos"), ("press", "Newest video")]  # the detour to google.com is gone
    assert r.calls == {"Plan": 1, "Check": 1}  # no other questions to the model


def test_plans_again_from_the_current_screen_when_the_check_fails(rig):
    r = rig([[S("search", "youtube", "mrbeast")], [S("click", "MrBeast channel")]], checks=(False, True))
    assert r.out.ok and r.mac.now.url.endswith("/@MrBeast")
    assert "not finished: click the channel" in r.prompts[2] and "MrBeast Gaming" in r.prompts[2]


def test_plans_again_when_something_is_missing_and_gives_up_honestly(rig):
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "Checkout button")], [S("click", "MrBeast channel")]])
    assert r.out.ok and "no “Checkout button”" in r.agent.history[1]
    r = rig([[S("search", "youtube", "mrbeast")]] * 9, checks=(False,))
    assert not r.out.ok and "couldn't finish" in r.out.summary


def test_looks_first_when_it_cannot_know_the_screen(rig):
    r = rig([[S("search", "youtube", "mrbeast"), S("look")], [S("click", "MrBeast channel")]])
    assert r.out.ok and r.calls == {"Plan": 2, "Check": 1} and "MrBeast Gaming" in r.prompts[1] and r.agent.failures == 0


def test_menus_files_and_sliders_work_in_any_app(rig, tmp_path):
    finder = FakeMac(front=("Finder", 7))
    finder.now = AppView(7, "Finder", "Downloads", "", 1, (0, 0, 900, 600), [el("slider", "Icon size", y=200, app="Finder", in_web=False)])
    r = rig([[S("menu", "File > New Folder"), S("type", "Icon size slider", "50%")]], mac=finder)
    assert finder.did == [("menu", "File > New Folder"), ("slider", "Icon size", "50%")] and not r.asked
    finder.did.clear()
    r = rig([[S("menu", "File > Compress")], [S("menu", "File > Move to Trash")]], mac=finder, allow=False)
    assert any("New Folder, Move to Trash" in p for p in r.prompts)  # it learns what the menu really has
    assert len(r.asked) == 1 and finder.did == []
    old, script = tmp_path / "report.pdf", tmp_path / "setup.command"
    old.write_text("x"), script.write_text("x")
    finder.files = [script, old]
    r = rig([[S("open_file", "report")]], mac=finder, pick=2)
    assert finder.did == [("file", "report.pdf")]
    finder.did.clear()
    r = rig([[S("open_file", "setup")]], mac=finder, pick=1, allow=False)
    assert finder.did == [] and "setup.command" in r.asked[0]  # opening it would run it


def test_waits_for_a_slow_page_and_never_works_from_an_old_view(rig):
    mac = FakeMac()
    real, looks = mac.press, []

    def slow_press(e, view, kind="single"):
        old = mac.now
        real(e, view, kind)
        new, mac.now, left = mac.now, old, [6]

        def look(pid, display):
            left[0] -= 1
            if left[0] <= 0:
                mac.now = new
            looks.append(mac.now.url)
            return mac.now

        mac.look = look

    mac.press = slow_press
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "MrBeast channel"), S("click", "Videos tab"), S("click", "first video in the list")]], mac=mac)
    assert r.out.ok and r.agent.failures == 0 and len(set(looks)) == 4


def test_stop_and_step_limit(rig):
    mac = FakeMac()
    mac.press = lambda *a: mac.agent.stop()
    real = ag.Agent.run

    def run(self, *a):
        mac.agent = self
        return real(self, *a)

    ag.Agent.run, keep = run, real
    try:
        r = rig([[S("search", "youtube", "mrbeast"), S("click", "MrBeast channel"), S("scroll", "down")]], mac=mac)
    finally:
        ag.Agent.run = keep
    assert not r.out.ok and r.out.summary == "Stopped." and ("scroll", "down") not in mac.did
    r = rig([[S("search", "youtube", "mrbeast"), *[S("scroll", "down")] * 11]] * 5, checks=(False,))
    assert not r.out.ok and r.out.steps == 30


# ----------------------------------------------------------------------------- finding what a step describes


def test_match_is_sure_only_when_one_thing_fits():
    items = ag.useful(SITE[f"{YT}/results?search_query=mrbeast"])
    assert ag.match("MrBeast channel", items)[0].url.endswith("/@MrBeast")
    assert ag.match("first video in the list", items)[0].name == "Old hit by MrBeast"
    assert ag.match("Search field", items)[0].kind == "search field"
    assert ag.match("Bluetooth switch", items)[0] is None
    shop = [el("link", f"Cable {i} ₹{i}99", y=i * 30, url=f"https://a.in/{i}") for i in range(3)]
    e, options = ag.match("cheapest result", shop)
    assert e is None and len(options) == 3  # needs judgement: the model gets the list
    two = [el("button", "Add"), el("button", "Add", y=300)]
    assert ag.match("Add button", two) == (None, two)
    settings = [el("row", "Appearance", container="sidebar"), el("radio button", "Dark"), el("radio button", "Light")]
    assert ag.match("Appearance in the sidebar", settings)[0].name == "Appearance" and ag.match("Dark", settings)[0].name == "Dark"


def test_what_is_below_the_fold_counts_in_page_order():
    links = videos("Newest", "A somewhat older video", "An even older video", "A very old video", "The oldest video here")
    for v in links:
        v.x, v.y, v.w, v.h = 10, 900, 0, 0  # how Chrome reports it before scrolling
    items = ag.useful(page("MrBeast", f"{YT}/@MrBeast/videos", el("link", "Terms", y=20, url=f"{YT}/t/terms"), *links))
    assert ag.match("first video in the list", items)[0].name == "Newest"


def test_asks_the_model_when_it_takes_judgement(rig):
    shop = "https://www.google.com/search?q=cable"
    result = "https://shop.example/2"
    site = {shop: page("cable", shop, *[el("link", f"Cable {p}", y=100 + 40 * i, url=f"https://shop.example/{i}") for i, p in enumerate(("$9", "$7", "$3"))]),
            result: page("Cable $3", result)}
    r = rig([[S("search", "google", "cable"), S("click", "cheapest result")]], mac=FakeMac(site),
            pick=lambda t: next(int(l[1:l.index("]")]) for l in t.splitlines() if "$3" in l))
    assert r.out.ok and r.mac.did[-1] == ("press", "Cable $3") and r.calls["Pick"] == 1


def test_cheapest_is_chosen_by_price(rig):
    shop = "https://www.amazon.com/s?k=cable"
    ag_url, control_search = "https://shop.example/", control.search_url
    links = []
    for i, (name, cost) in enumerate((("Cable A 2m", "$12.99"), ("Cable B 1m", "$4.49"), ("Cable C very long", "$1,007.00"), ("Cable clip for desks", "$2.00"))):
        links += [el("link", name, y=100 + 50 * i, url=f"{ag_url}{i}", order=10 * i), el("link", cost, y=120 + 50 * i, url=f"{ag_url}{i}", order=10 * i + 3)]
    site = {control_search("amazon", "cable"): page("cable", shop, *links), f"{ag_url}1": page("Cable B", f"{ag_url}1")}
    r = rig([[S("search", "amazon", "cable"), S("click", "cheapest result in the list")]], mac=FakeMac(site), pick=2)
    asked = next(p for p in r.prompts if "sorted by price" in p)
    assert [asked.index(n) for n in ("Cable clip", "Cable B", "Cable A", "Cable C")] == sorted(asked.index(n) for n in ("Cable clip", "Cable B", "Cable A", "Cable C"))
    assert r.mac.did[-1] == ("press", "Cable B 1m")


def test_thumbnail_and_title_count_once():
    box = el("clickable element", "I Built 100 Wells 5M views", strong=False)
    box.w, box.h = 300, 200
    v = page("x", "u", el("link", "", y=110, url=f"{YT}/watch?v=1"), el("link", "I Built 100 Wells", y=180, url=f"{YT}/watch?v=1"), box, el("close button", ""))
    assert [e.name for e in ag.useful(v) if not e.name.startswith("Header")] == ["I Built 100 Wells"]


def test_the_main_list_is_found_by_structure_on_any_site():
    def site(pattern, n, x=0):
        return [el("link", f"Some descriptive title {i}", y=200 + i * 30, url=pattern.format(i=i)) for i in range(n)]

    menu = [el("link", "Shorts", url="https://a.example/shorts/"), el("link", "All about this site", url="https://a.example/about")]
    for pattern in ("https://a.example/watch?v={i}x", "https://a.example/ollama/x/issues/{i}", "https://a.example/Nice-Thing-{i}/dp/B0{i}/ref=1",
                    "https://a.example/2026/12/{i}/some-story"):
        assert ag.match("first result in the list", menu + site(pattern, 6))[0].url == pattern.format(i=0)
    two_lists = site("https://a.example/p/{i}", 5) + site("https://a.example/q/x/{i}", 5)
    assert ag.match("first result in the list", menu + two_lists)[0] is None  # not obvious: the model decides


def on_page(*elements, title="My page", url="https://site.example/x"):
    mac = FakeMac(front=("Google Chrome", 7))
    mac.now = page(title, url, *elements)
    return mac


def test_leaves_the_users_open_page_alone(rig):
    link = el("link", "MrBeast", y=200, url=f"{YT}/@MrBeast")
    r = rig([[S("click", "MrBeast link")]], mac=on_page(link))
    assert r.mac.did == [] and "user's" in r.agent.history[0]
    r = rig([[S("click", "MrBeast link")]], mac=on_page(link), request="click mrbeast on this page")
    assert r.mac.did == [("press", "MrBeast")]


def test_does_not_act_in_a_tab_the_user_switched_to(rig):
    mac = FakeMac()
    mac.title = lambda pid: "My video - YouTube - Google Chrome"
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "MrBeast channel")]], mac=mac)
    assert [d[0] for d in mac.did] == ["open"] and "My video" in r.agent.history[1]


def test_asks_before_consequential_clicks_and_respects_no(rig):
    mac = on_page(el("button", "Buy now", y=200), el("button", "Clear", y=240, effect="destructive"))
    r = rig([[S("click", "Buy now button")], [S("click", "Clear button")]], mac=mac, allow=False)
    assert len(r.asked) == 2 and mac.did == []


@pytest.mark.parametrize("label,kind,asks", [
    ("Send", "button", True), ("Subscribe to MrBeast.", "button", True), ("Place order", "button", True),
    ("Delete account", "link", True), ("I Deleted My Whole Channel For $1", "link", False),
    ("Add to Cart", "button", True), ("Search", "button", False), ("Play", "button", False), ("MrBeast", "link", False), ("Sender", "button", False),
])
def test_which_clicks_need_an_ok(label, kind, asks):
    assert bool(ag.consequence_of_click(el(kind, label))) is asks


def test_typing_rules(rig):
    r = rig([[S("type", "Password", "x")]], mac=on_page(el("password field", "Password", y=200)))
    assert r.mac.did == [] and "Password" in r.agent.history[0]
    message = on_page(el("text area", "Message Sam", y=200))
    r = rig([[S("type", "Message Sam", "hi"), S("press", "", "enter")]], mac=message, allow=False, request="answer Sam on this page")
    assert message.did == [("keys", "hi")] and "Message Sam" in r.asked[0]  # typed, but not sent
    search = on_page(el("search field", "Search", y=200))
    r = rig([[S("type", "Search field", "cats"), S("press", "", "enter")]], mac=search, request="search this site for cats")
    assert search.did == [("set", "Search", "cats"), ("key", "enter")] and not r.asked


def test_only_web_addresses_can_be_opened():
    assert control.search_url("YouTube", "a & b") == f"{YT}/results?search_query=a%20%26%20b"
    assert "site%3Anytimes.com" in control.search_url("nytimes.com", "ai")
    assert control.clean_url("example.com/a") == "https://example.com/a"
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "not a site", "https://me:pw@evil.com", "ssh://host.com"):
        with pytest.raises(control.ControlError):
            control.clean_url(bad)


def test_nothing_can_move_the_real_cursor():
    source = open(control.__file__).read() + open(ag.__file__).read()
    for name in ("CGWarpMouseCursorPosition", "CGDisplayMoveCursorToPoint", "kCGHIDEventTap", "kCGSessionEventTap", "CGEventPost("):
        assert name not in source


def test_keys_and_apps():
    assert control.parse_keys("Command + Shift+T")[2] == "shift+cmd+t"
    assert control.parse_keys("Return")[2] == "enter" and control.parse_keys("Page_Down")[2] == "pagedown"
    for bad in ("", "cmd+banana", "hyper+a"):
        with pytest.raises(control.ControlError):
            control.parse_keys(bad)
    apps = {"Google Chrome": 1, "Notes": 2, "System Settings": 3}
    assert control.find_app("chrome", apps) == 1 and control.find_app("Notes.app", apps) == 2
    assert control.find_app("settings", apps) == 3 and control.find_app("Photoshop", apps) is None


def test_an_app_without_a_window_can_still_be_used_through_its_menus(rig):
    mac = FakeMac(front=("TextEdit", 7))
    mac.now = AppView(7, "TextEdit")
    mac.menu_bar = {"File > New": True}
    r = rig([[S("menu", "File > New")]], mac=mac)
    assert mac.did == [("menu", "File > New")] and r.out.seconds < 2


def test_works_on_when_the_window_is_on_another_space(rig):
    site = {u: AppView(v.pid, v.app, v.title, v.url, v.window_number, v.window_box, v.elements, on_screen=False) for u, v in SITE.items()}
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "MrBeast channel"), S("click", "Videos tab"), S("click", "first video in the list")]], mac=FakeMac(site))
    assert r.out.ok and r.mac.did[-1] == ("press", "Newest video")


def test_short_titles_belong_to_the_list_but_buttons_do_not():
    names = ("Play all", "Finale", "A long descriptive title", "Another long descriptive title", "One more descriptive title", "The last descriptive title")
    links = [el("link", n, y=100 + i * 30, url=f"https://a.example/watch?v={i}x", order=10 * i + 10) for i, n in enumerate(names)]
    v = page("videos", "https://a.example/videos", *links)
    v.texts = [Element(0, 0, 1, 1, "ax", "text", label=n, in_web=True, order=10 * i + 10 + j) for i in range(1, 6) for j, n in ((2, f"{i}M views"), (3, f"{i} days ago"))]
    assert ag.match("first video in the list", ag.useful(v))[0].name == "Finale"


def shop_page():
    """Prices and ratings are written next to the products, in links and texts of their own (as in most shops)."""
    goods, texts = [], []
    for i, (name, cost, stars) in enumerate((("Cable A braided 2m", "₹1,299", "4.1 stars"), ("Cable B black 1m", "INR 449", "4.8 stars"),
                                              ("Cable C long 5m", "₹899", "3.0 stars"), ("Cable clip for desks", "₹99", "4.9 stars"))):
        goods.append(el("link", name, y=100 + 50 * i, url=f"https://a.example/x/click?item={i}", order=10 * i + 1))
        goods.append(el("link", cost, y=120 + 50 * i, url=f"https://a.example/track?{i}", order=10 * i + 4))
        texts += [Element(0, 0, 1, 1, "ax", "text", label="List: ₹5", in_web=True, order=10 * i + 2), Element(0, 0, 1, 1, "ax", "text", label=stars, in_web=True, order=10 * i + 6)]
    v = page("cable", "https://www.amazon.com/s?k=cable", *goods)
    v.texts = texts
    return v


def test_items_are_compared_by_what_is_written_next_to_them(rig):
    site = {control.search_url("amazon", "cable"): shop_page(), "https://a.example/x/click?item=1": page("Cable B", "https://a.example/b")}
    site["https://a.example/x/click?item=1"].url = "https://a.example/x/click?item=1"
    for what, pick in (("cheapest product in the list", 2), ("best rated product in the list", 2)):
        r = rig([[S("search", "amazon", "cable"), S("click", what)]], mac=FakeMac(dict(site)), pick=pick)
        asked = next(p for p in r.prompts if "Step: click" in p)
        assert r.mac.did[-1] == ("press", "Cable B black 1m") and "4.8 stars" in asked and r.out.ok
    assert "compared the 4 items" in rig([[S("search", "amazon", "cable"), S("click", "cheapest product in the list")]], mac=FakeMac(dict(site)), pick=2).out.summary


def test_does_not_repeat_what_failed_twice(rig):
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "Bluetooth switch")]] + [[S("click", "Bluetooth switch")]] * 6)
    assert not r.out.ok and r.agent.failures == 2


def test_a_question_gets_an_answer(rig):
    assert all(map(ag.is_question, ("how tall is the eiffel tower", "calculate 3 times 4", "is bluetooth on", "battery level?")))
    assert ag.is_question("what wifi am i connected to") and not ag.is_question("open the latest mrbeast video")
    r = rig([[S("search", "youtube", "mrbeast")]], request="how many subscribers does mrbeast have")
    assert r.out.ok and r.out.summary.startswith("Done")  # no answer given: it says what is open


def test_filters_and_menus_are_not_the_list():
    filters = [el("link", f"Apply this filter number {i}", y=20 + i, url=f"https://a.example/s?k={i}", order=i) for i in range(30)]
    goods = [el("link", f"Some product title {i}", y=300 + i, url=f"https://a.example/p/{i}7/x", order=100 + 10 * i) for i in range(6)]
    v = page("shop", "https://a.example/s", *filters, *goods)
    v.texts = [Element(0, 0, 1, 1, "ax", "text", label=n, in_web=True, order=100 + 10 * i + 2 + j) for i in range(6) for j, n in enumerate((f"4.{i} stars", f"{i} days ago"))]
    assert ag.match("first result in the list", ag.useful(v))[0].name == "Some product title 0"


def test_never_acts_on_a_page_that_did_not_load(rig):
    empty = {f"{YT}/results?search_query=mrbeast": page("New Tab", "", el("link", "Some other site", url="https://b.example/"))}
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "first result in the list")]], mac=FakeMac(empty), pick=1)
    assert not r.out.ok and not [d for d in r.mac.did if d[0] == "press"] and "did not load" in r.out.summary


def test_counts_and_buttons_are_not_titles():
    assert not any(map(ag.is_title, ("14,351 ratings", "See options", "4K+ bought", "3 of 5")))
    assert all(map(ag.is_title, ("7 Days Stranded in The Arctic", "Cable A 2m", "$250,000 Hunger Games")))


def test_waits_for_the_list_before_comparing(rig):
    full, address = shop_page(), control.search_url("amazon", "cable")
    header = page("cable", full.url, *[el("link", f"Some menu entry {i}", url=f"https://a.example/m/{i}") for i in range(5)])
    header.loading = True
    mac = FakeMac({address: header, "https://a.example/x/click?item=1": page("Cable B", "https://a.example/x/click?item=1")})
    looks = [0]

    def look(pid, display):
        looks[0] += 1
        return full if mac.now is header and looks[0] > 12 else mac.now

    mac.look = look
    r = rig([[S("search", "amazon", "cable"), S("click", "cheapest product in the list")]], mac=mac, pick=2)
    assert r.out.ok and r.calls["Pick"] == 1 and mac.did[-1] == ("press", "Cable B black 1m")


def test_the_model_sees_the_list_and_not_only_the_menus(rig):
    menus = [el("link", f"Apply this filter number {i}", y=20 + i, url=f"https://a.example/s?k={i}", order=i) for i in range(60)]
    v = shop_page()
    for e in [*v.elements, *v.texts]:
        e.order += 100
    v.elements = menus + v.elements
    r = rig([[S("search", "amazon", "cable")], [S("look")]], mac=FakeMac({control.search_url("amazon", "cable"): v}), checks=(False,))
    seen = next(p for p in r.prompts if "Problem:" in p)
    assert "Main list (4 items)" in seen and "Cable clip for desks" in seen
    assert r.calls["Plan"] == 2  # "look" again would show the same screen


def test_a_place_on_an_items_page_is_the_same_item():
    v = page("shop", "https://a.example/s", el("link", "14,351 ratings from our customers", url="https://a.example/p/1#reviews", order=1),
             el("link", "Cable B black 1m", url="https://a.example/p/1", order=2))
    links = lambda: [e.name for e in ag.useful(v) if e.kind == "link"]
    assert len(links()) == 1
    assert ag.target("https://a.example/p/1#reviews", v.url) == "https://a.example/p/1"
    assert ag.target("https://mail.example/#inbox", "https://mail.example/#sent") == "https://mail.example/#inbox"
    next(e for e in v.elements if e.url.endswith("#reviews")).label = "14,351 ratings"
    assert links() == ["Cable B black 1m"]


def test_waits_for_the_user_when_the_browser_hides_the_page(rig):
    """A tab opened in a window that is completely covered has no contents until the window is visible again."""
    address = f"{YT}/results?search_query=mrbeast"
    hidden, mac, looks = AppView(7, "Google Chrome", "mrbeast - YouTube", "", 1, (0, 0, 9, 9), [], on_screen=False), FakeMac(), [0]

    def look(pid, display):
        looks[0] += 1
        return hidden if mac.now.url == address and looks[0] < 90 else mac.now

    mac.look = look
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "MrBeast channel")]], mac=mac)
    assert r.out.ok and mac.did[-1][0] == "press"


def test_similar_buttons_are_not_confused():
    save = [el("button", "Save As…", in_web=False), el("button", "Cancel", y=200, in_web=False)]
    assert ag.match("Save", save)[0] is None and ag.match("Save button", save)[0] is None
    assert ag.match("Save button", [*save, el("button", "Save", y=300, in_web=False)])[0].name == "Save"
    assert ag.match("Issues tab", [el("link", "Issues (2.8k)", url="https://a.example/issues")])[0] is not None


def test_types_into_an_app_that_has_no_text_field(rig):
    mac = FakeMac(front=("Calculator", 7))
    show = lambda n: Element(0, 0, 1, 1, "ax", "text", label=n)
    mac.now = AppView(7, "Calculator", "Calculator", "", 1, (0, 0, 300, 400), [el("button", str(i), app="Calculator", in_web=False) for i in range(9)], [show("0")])

    def type_keys(pid, text):
        mac.did.append(("type", text))
        mac.now = AppView(7, "Calculator", "Calculator", "", 1, (0, 0, 300, 400), mac.now.elements, [show("19,481")])

    mac.type_keys = type_keys
    r = rig([[S("type", "the display", "847*23")]], mac=mac, request="calculate 847 times 23 in calculator", answer="19,481")
    assert r.out.summary == "19,481"
    assert r.out.ok and mac.did == [("type", "847*23")] and "19,481" in r.prompts[-1]  # the model reads the result


def test_a_list_of_links_to_other_sites():
    """News sites: every story leads somewhere else, and "5 hours ago" / "88 comments" lead to the same kind of page."""
    links, texts = [], []
    for i in range(6):
        links += [el("link", f"Something interesting happened {'abcdef'[i]}", y=100 + 40 * i, url=f"https://site{i}.example/{i}/story", order=20 * i + 100),
                  el("link", f"{i + 2} hours ago", y=110 + 40 * i, url=f"https://news.example/item?id={i}", order=20 * i + 108),
                  el("link", f"{i * 7} comments", y=110 + 40 * i, url=f"https://news.example/item?id={i}#c", order=20 * i + 112)]
        texts.append(Element(0, 0, 1, 1, "ax", "text", label=f"{i}42 points", in_web=True, order=20 * i + 104))
    v = page("News", "https://news.example/", *links)
    v.texts = texts
    assert ag.match("first story in the list", ag.useful(v))[0].name == "Something interesting happened a"
    logo = [el("link", "The logo of this site", url="https://news.example/", order=70), el("link", "new", url="https://news.example/new", order=72)]
    v.elements = [*logo, *v.elements]
    assert ag.match("first story in the list", ag.useful(v))[0].name == "Something interesting happened a"  # the header is no story
    # the top story is a post on the site itself: not the same kind of link, so the model decides
    v.elements = [el("link", "Ask: what are you working on", url="https://news.example/item?id=99", order=80), *v.elements]
    v.texts = [*texts, *(Element(0, 0, 1, 1, "ax", "text", label=n, in_web=True, order=o) for n, o in (("77 points", 84), ("9 hours ago", 86)))]
    e, options = ag.match("first story in the list", ag.useful(v))
    assert e is None and options[0].name.startswith("Ask:")


def test_chooses_from_what_is_in_the_menu(rig):
    mac = FakeMac(front=("Finder", 7))
    mac.now = AppView(7, "Finder", "Downloads", "", 1, (0, 0, 900, 600), [el("button", "Back", app="Finder", in_web=False)])
    r = rig([[S("menu", "File")]], mac=mac, pick=1, request="make a new folder")
    assert r.out.ok and mac.did == [("menu", "File > New Folder")] and "[1] New Folder" in r.prompts[1]


def test_presses_again_when_a_page_swallows_the_click(rig):
    mac = FakeMac()
    real, pressed = mac.press, Counter()

    def press(e, view, kind="single"):
        pressed[e.name] += 1
        if e.name == "Newest video" and pressed[e.name] == 1:
            return  # the list was still being drawn
        real(e, view, kind)

    mac.press = press
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "MrBeast channel"), S("click", "Videos tab"), S("click", "first video in the list")]], mac=mac)
    assert r.out.ok and pressed["Newest video"] == 2 and r.calls["Plan"] == 1 and max(pressed[n] for n in pressed if n != "Newest video") == 1


def test_reads_the_answer_to_a_question(rig):
    tower = page("Tower", "https://a.example/tower", el("link", "Home", url="https://a.example/"))
    tower.texts = [Element(0, 0, 1, 1, "ax", "text", label=n, in_web=True, order=i) for i, n in enumerate(
        [f"Unrelated sentence number {i} about something else entirely." for i in range(80)] + ["The tower is 330 metres (1,083 ft) tall."] + ["More text."] * 30)]
    r = rig([[S("open_url", "", "a.example/tower"), S("look")]], mac=FakeMac({"https://a.example/tower": tower}), request="how tall is the tower", answer="330 metres")
    assert r.out.ok and r.out.summary == "330 metres" and r.calls == {"Plan": 1, "Check": 1}
    assert "330 metres (1,083 ft)" in r.prompts[-1] and len(r.prompts[-1]) < 3500


def test_never_picks_from_the_list_of_the_previous_tab(rig):
    """Sites change the address and mark the tab at once; the old list stays there for a moment."""
    home = [el("link", f"Recommended old video {i}", y=300 + i, url=f"{YT}/watch?v=old{i}x") for i in range(6)]
    site = dict(SITE)
    channel = site[f"{YT}/@MrBeast"]
    site[f"{YT}/@MrBeast"] = page(channel.title, channel.url, *[e for e in channel.elements if not e.name.startswith("Header")], *home)
    mac = FakeMac(site)
    looks = [0]

    def look(pid, display):
        if mac.now.url != f"{YT}/@MrBeast/videos":
            return mac.now
        looks[0] += 1
        if looks[0] > 12:
            return mac.now
        return page(mac.now.title, mac.now.url, el("tab", "Videos", x=200, value="selected"), *home)

    mac.look = look
    r = rig([[S("search", "youtube", "mrbeast"), S("click", "MrBeast channel"), S("click", "Videos tab"), S("click", "first video in the list")]], mac=mac)
    assert r.out.ok and mac.did[-1] == ("press", "Newest video") and not [d for d in mac.did if "old video" in d[1] and "Recommended" in d[1]]


def test_not_found_is_not_an_answer(rig):
    r = rig([[S("search", "youtube", "mrbeast")], [S("click", "MrBeast channel")]], request="how many subscribers does mrbeast have", answer=("Not found on current page", "532M"))
    assert r.out.ok and r.out.summary == "532M" and r.calls["Check"] == 2


def test_stop_does_not_wait_for_the_model(tmp_path):
    busy, release = threading.Event(), threading.Event()

    def ask_model(self, *args):
        busy.set()
        release.wait(10)

    a = type("A", (ag.Agent,), {"ask_model": ask_model})(
        FakeMac(), FakeCursor(), lambda what, why: True, lambda q: "", tmp_path, log=lambda m: None)
    out = []
    t = threading.Thread(target=lambda: out.append(a.run("open my calendar", DISPLAY)))
    t.start()
    assert busy.wait(5)
    a.stop()
    t.join(1)
    release.set()
    assert out and not out[0].ok and out[0].summary == "Stopped."
