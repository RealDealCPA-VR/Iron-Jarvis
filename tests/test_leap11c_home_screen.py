"""Next leaps 11-c: "Add to Home Screen" gives a real Iron Jarvis icon.

  H1 the manifest names 192 and 512 px PNG icons and the layout an opaque
     180 px apple-touch-icon (iOS does not use the SVG); each is the app's own
     tile, exactly what ``scripts/make_phone_icons.py`` makes from
     ``desktop/assets/icon.png``.
  H2 the door for your phone serves exactly these files without the cookie
     (a phone asks for them without it), GET and HEAD only; every other file
     and every page still needs it, and a caller off Tailscale is refused.
  H3 every file the door serves this way is one the dashboard has, and both
     builds carry ``dashboard/public`` beside the pages.
  H4 (review round 2) "Add to Home Screen" on the door's own pages (the
     pairing page an iPhone is on when it reads the card's tip) gives Iron
     Jarvis: each page names the manifest (start page "/"), the apple icon
     and the app's name, its CSP lets the manifest and the icons load, and a
     phone this PC has signed in that opens ``/pair`` goes on to the app: to
     the page a link named, or to "/" while the PC shows no code (while it
     shows one, the form stays so the phone can sign in again, D-11.2).
"""

from __future__ import annotations

import html
import importlib.util
import re
from pathlib import Path

import httpx
import pytest
from PIL import Image

from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone.door import PhoneDoor

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / "dashboard"
PUBLIC = DASH / "public"
INSTALL = "install-word-for-the-home-screen-tests"
PC = "100.100.1.1"
PHONE = "100.64.0.5"


def _script():
    spec = importlib.util.spec_from_file_location("make_phone_icons", ROOT / "scripts" / "make_phone_icons.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


# --------------------------------------------------------------------------- #
# H1 the icons
# --------------------------------------------------------------------------- #


def test_the_manifest_names_the_png_icons_and_the_layout_the_apple_touch_icon():
    manifest = _read(DASH / "app" / "manifest.ts")
    for size in (192, 512):
        assert re.search(rf'src: "/icon-{size}\.png",\s*type: "image/png",\s*sizes: "{size}x{size}"', manifest), size
    layout = _read(DASH / "app" / "layout.tsx")
    assert re.search(r'apple: \[\{ url: "/apple-touch-icon\.png", sizes: "180x180", type: "image/png" \}\]', layout)


@pytest.mark.parametrize("name,size,opaque", [
    ("icon-192.png", 192, False), ("icon-512.png", 512, False), ("apple-touch-icon.png", 180, True),
])
def test_each_icon_has_its_size_and_the_apple_one_is_opaque(name, size, opaque):
    with Image.open(PUBLIC / name) as im:
        assert im.format == "PNG" and im.size == (size, size), (name, im.size)
        if opaque:
            assert "A" not in im.getbands(), "iOS fills a transparent pixel with black"
        else:
            rgba = im.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0, "the tile's corners stay transparent"
            assert rgba.getpixel((size // 2, size // 2))[3] == 255


def test_the_committed_icons_are_the_app_icon_as_the_script_makes_them():
    assert _script().stale() == []


def test_the_script_notices_a_stale_icon(tmp_path, monkeypatch):
    mod = _script()
    for name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
        (tmp_path / name).write_bytes((PUBLIC / name).read_bytes())
    monkeypatch.setattr(mod, "OUT_DIR", tmp_path)
    assert mod.stale() == []
    Image.new("RGBA", (192, 192), (255, 0, 0, 255)).save(tmp_path / "icon-192.png")
    (tmp_path / "apple-touch-icon.png").unlink()
    assert mod.stale() == ["icon-192.png differs from the app icon", "apple-touch-icon.png is missing"]


# --------------------------------------------------------------------------- #
# H2 the door serves exactly these without the cookie
# --------------------------------------------------------------------------- #


@pytest.fixture
def door(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    d = PhoneDoor(app.state.platform, app)
    asked: list[str] = []

    def dashboard(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, headers={"content-type": "image/png"}, stream=httpx.ByteStream(b"PNG"))

    d._http = httpx.AsyncClient(transport=httpx.MockTransport(dashboard), base_url="http://127.0.0.1:1")
    d.asked = asked  # type: ignore[attr-defined]
    yield d


def _client(d: PhoneDoor, from_ip: str = PHONE) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=d, client=(from_ip, 51000))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{PC}:8789", follow_redirects=False)


async def test_the_home_screen_files_are_served_without_the_cookie(door):
    async with _client(door) as c:
        for path in sorted(A.HOME_SCREEN_FILES):
            got = await c.get(path)
            assert got.status_code == 200, (path, got.text)
            head = await c.head(path)
            assert head.status_code == 200, path
    assert sorted(set(door.asked)) == sorted(A.HOME_SCREEN_FILES)
    await door._http.aclose()


async def test_nothing_else_is_served_without_the_cookie(door):
    async with _client(door) as c:
        for path in ("/favicon.ico", "/_next/static/chunks/main.js", "/icon-192.png.map", "/icons/icon-192.png",
                     "/apple-touch-icon-precomposed.png", "/public/icon-192.png"):
            got = await c.get(path)
            assert got.status_code == 401, (path, got.status_code)
        page = await c.get("/chat")
        assert page.status_code == 303 and page.headers["location"].startswith("/pair")
        api = await c.get("/api/health")
        assert api.status_code == 401
        # A home-screen file is read only: a POST without the cookie meets
        # the cookie's refusal like any other request.
        posted = await c.post("/icon-192.png", content=b"x")
        assert posted.status_code == 401
    assert door.asked == []
    await door._http.aclose()


async def test_a_caller_off_tailscale_gets_no_icon(door):
    async with _client(door, from_ip="192.168.1.20") as c:
        got = await c.get("/icon-192.png")
        assert got.status_code == 403
    assert door.asked == []
    await door._http.aclose()


# --------------------------------------------------------------------------- #
# H3 every such file exists, and both builds carry it
# --------------------------------------------------------------------------- #


def test_every_home_screen_file_is_one_the_dashboard_has():
    made_by_app = {"/manifest.webmanifest": DASH / "app" / "manifest.ts", "/icon.svg": DASH / "app" / "icon.svg"}
    for path in sorted(A.HOME_SCREEN_FILES):
        where = made_by_app.get(path, PUBLIC / path.lstrip("/"))
        assert where.is_file(), (path, where)
    # Every icon the manifest and the layout name is served this way.
    named = set(re.findall(r'(?:src|url): "(/[^"]+)"', _read(DASH / "app" / "manifest.ts") + _read(DASH / "app" / "layout.tsx")))
    assert named and named <= A.HOME_SCREEN_FILES, named - A.HOME_SCREEN_FILES


def test_both_builds_carry_the_dashboards_public_folder():
    windows = _read(ROOT / "desktop" / "build-installer.ps1")
    assert '$PublicSrc = Join-Path $Dashboard "public"' in windows
    assert 'Copy-Item -Recurse -Force $PublicSrc (Join-Path $Standalone "public")' in windows
    linux = _read(ROOT / ".github" / "workflows" / "linux-release.yml")
    assert "if [ -d public ]; then cp -r public .next/standalone/public; fi" in linux


# --------------------------------------------------------------------------- #
# H4 (review round 2) Add to Home Screen from the door's own pages
# --------------------------------------------------------------------------- #

ORIGIN = f"http://{PC}:8789"


def _head(page: str) -> str:
    assert "</head>" in page, page
    return page.split("</head>", 1)[0]


async def _pair(d: PhoneDoor, c: httpx.AsyncClient, name: str = "Pocket") -> str:
    code, _ = d.codes.make()
    r = await c.post("/pair", data={"code": code, "name": name}, headers={"Origin": ORIGIN})
    assert r.status_code == 303 and r.headers["location"] == "/chat", r.text
    return c.cookies.get("ij_phone") or ""


async def test_the_pairing_page_names_the_manifest_the_apple_icon_and_the_apps_name(door):
    from iron_jarvis.phone import door as PD

    async with _client(door) as c:
        pages = {"pair": await c.get("/pair"), "on your pc": None}
    pages["on your pc"] = PD.on_your_pc_page().decode("utf-8")
    for what, got in pages.items():
        text = got if isinstance(got, str) else got.text
        head = _head(text)
        assert '<link rel="manifest" href="/manifest.webmanifest">' in head, what
        assert '<link rel="apple-touch-icon" href="/apple-touch-icon.png" sizes="180x180">' in head, what
        assert '<meta name="apple-mobile-web-app-title" content="Iron Jarvis">' in head, what
        assert '<meta name="application-name" content="Iron Jarvis">' in head, what
        # Every file the head names is one the door serves without the cookie.
        named = set(re.findall(r'href="([^"]+)"', head))
        assert named and named <= A.HOME_SCREEN_FILES, (what, named - A.HOME_SCREEN_FILES)
    # The manifest starts the app at "/", never at the page it was added from.
    assert re.search(r'start_url: "/",', _read(DASH / "app" / "manifest.ts"))
    await door._http.aclose()


async def test_the_pairing_pages_csp_lets_the_manifest_and_icons_load_and_still_no_script(door):
    async with _client(door) as c:
        got = await c.get("/pair")
    csp = [p.strip() for p in got.headers["content-security-policy"].split(";")]
    assert "default-src 'none'" in csp
    assert "manifest-src 'self'" in csp and "img-src 'self'" in csp, csp
    assert not any(p.startswith(("script-src", "connect-src")) for p in csp), csp
    assert "<script" not in got.text.lower()
    await door._http.aclose()


async def test_a_signed_in_phone_that_opens_the_pairing_page_goes_on_to_the_app(door):
    from iron_jarvis.phone import door as PD

    async with _client(door) as c:
        cookie = await _pair(door, c)
        assert cookie and door.codes.active() is None, "the code was used"
        for method in ("GET", "HEAD"):
            got = await c.request(method, "/pair")
            assert got.status_code == 303 and got.headers["location"] == "/", (method, got.status_code)
        # A link's page, when the pairing page was reached with one.
        got = await c.get("/pair?why=link&next=%2Fchat%3Fcard%3Dapr_1")
        assert got.status_code == 303 and got.headers["location"] == "/chat?card=apr_1"
        # Never another site: a bad page named goes to "/".
        got = await c.get("/pair?why=link&next=%2F%2Felsewhere.example%2Fchat%3Fcard%3Dx")
        assert got.status_code == 303 and got.headers["location"] == "/"
        # A letter outside plain ASCII leaves percent-encoded.
        got = await c.get("/pair?why=link&next=%2Fchat%3Fthread%3D%C3%A9t%C3%A9")
        assert got.status_code == 303 and got.headers["location"] == "/chat?thread=%C3%A9t%C3%A9"
    async with _client(door) as fresh:
        # No sign-in: the form, as before.
        got = await fresh.get("/pair")
        assert got.status_code == 200 and "Code from your PC" in got.text
        assert PD.OPEN_APP not in got.text
    await door._http.aclose()


async def test_while_the_pc_shows_a_code_a_signed_in_phone_can_sign_in_again_or_open_the_app(door):
    from iron_jarvis.phone import door as PD

    async with _client(door) as c:
        first = await _pair(door, c)
        code, _ = door.codes.make()
        got = await c.get("/pair?why=off")
        assert got.status_code == 200, got.status_code
        assert html.escape(PD.SIGNED_IN) in got.text and f'<a class="b" href="/">{PD.OPEN_APP}</a>' in got.text
        assert 'action="/pair"' in got.text, "the form stays"
        assert html.escape(PD.SWITCHED_OFF) not in got.text and 'role="alert"' not in got.text
        # Typing the code there signs the same phone in again (D-11.2).
        r = await c.post("/pair", data={"code": code, "name": "Pocket"}, headers={"Origin": ORIGIN})
        assert r.status_code == 303
        again = c.cookies.get("ij_phone") or ""
        assert again and again != first and again.split(".", 1)[0] == first.split(".", 1)[0]
        got = await c.get("/pair")
        assert got.status_code == 303 and got.headers["location"] == "/"
    await door._http.aclose()


async def test_a_switched_off_phone_that_opens_the_pairing_page_gets_the_form_and_why(door):
    from iron_jarvis.phone import door as PD

    async with _client(door) as c:
        cookie = await _pair(door, c)
        await door.switch_off(cookie.split(".", 1)[0])
        got = await c.get("/pair?why=off")
        assert got.status_code == 200 and html.escape(PD.SWITCHED_OFF) in got.text
        assert PD.OPEN_APP not in got.text
    await door._http.aclose()
