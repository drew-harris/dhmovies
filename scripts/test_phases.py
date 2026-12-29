"""End-to-end acceptance checks. All accounts and media live in a disposable stack."""
import base64
import http.client
import json
import os
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from playwright.sync_api import sync_playwright, expect

from jellyfin import Jellyfin
import dev
from test_auth import isolated


class Stack:
    def __init__(self, compose, data):
        self.compose, self.data = compose, data
        compose("up", "--wait", "jellyfin")
        self.tv = compose("port", "jellyfin", "8096", capture=True)
        self.jf = Jellyfin(self.tv)
        config = data / "data/config/config.yaml"
        config.write_text(config.read_text().replace("jellyfin:\n", f"jellyfin:\n  public_url: http://{self.tv}\n")
                          + "catalog:\n  online: false\n")
        catalog = data / "data/cache/catalog"
        for folder in ("titles", "pictures"):
            (catalog / folder).mkdir(parents=True)
        for title, name in [("tt9999902", "Orchard Test"), ("tt9999903", "Another Orchard")]:
            meta = {"id": title, "type": "movie", "name": name, "year": 2025}
            (catalog / "titles" / (title + ".json")).write_text(json.dumps({"meta": meta}))
        if sys.argv[1] == "tv":
            series = dict(id="tt9999901", type="series", name="Harbor Lights", year=2025,
                          videos=[dict(season=1, episode=n, released=f"{year}-01-01T00:00:00.000Z")
                                  for n, year in enumerate([2025, 2025, 2025, 2099], 1)])
            (catalog / "titles/tt9999901.json").write_text(json.dumps({"meta": series}))
        (catalog / "pictures/tt9999902.poster").write_bytes(base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aZ9sAAAAASUVORK5CYII="))
        self.jf.setup(data, "test")
        self.key = (data / "secrets/jellyfin-key").read_text().strip()
        self.password = (data / "jellyfin-admin-password").read_text().strip()
        compose("up", "--no-build", "--wait")
        self.cli("admin", "bootstrap", "drew")
        self.address = compose("port", "movies", "47919", capture=True)
        self.admin = self.login("drew", self.password)

    def cli(self, *args):
        self.compose("exec", "-T", "movies", "torrential", *args)

    def snapshot(self):
        container = self.compose("ps", "-q", "movies", capture=True)
        return dev.run("docker", "run", "--rm", "--network=none", "--volumes-from", container,
                       "--user", f"{os.getuid()}:{os.getgid()}", "python:3.13-alpine", "python", "-c",
                       """import sqlite3,time
c=sqlite3.connect('file:/data/state/state.db?mode=ro',uri=True)
print('remaining:', c.execute("select abandoned-? from managed_jobs",(int(time.time()),)).fetchall())
for t in ['jobs','deletions','user_downloads','media_requests','media_links','plays']:
    print(t,c.execute('select count(*) from '+t).fetchone()[0])
print('kept',c.execute('select by_hand from plays').fetchall())
""", capture=True)

    def call(self, path, body=None, cookie=None, status=200):
        conn = http.client.HTTPConnection(self.address, timeout=60)
        try:
            conn.request("POST" if body is not None else "GET", path,
                         json.dumps(body) if body is not None else None,
                         {"Cookie": self.admin if cookie is None else cookie,
                          "Origin": "http://" + self.address, "Content-Type": "application/json"})
            response = conn.getresponse()
            raw = response.read()
            assert self.key.encode() not in raw and self.password.encode() not in raw
            assert response.status == status, (path, response.status, status, raw[:200] if response.status >= 400 else "")
            if path == "/api/auth/login" and status == 200:
                return response.getheader("Set-Cookie").split(";")[0]
            if path == "/api/title/play":
                return json.loads(raw.splitlines()[-1])
            if path == "/api/search":
                return json.loads(raw.splitlines()[-1])["result"]["releases"]
            return json.loads(raw) if raw else None
        finally:
            conn.close()

    def login(self, name, password, status=200):
        return self.call("/api/auth/login", {"username": name, "password": password}, "", status)

    def jf_login(self, name, password):
        result = self.jf.request("/Users/AuthenticateByName", {"Username": name, "Pw": password},
                                 login=True, check=True)
        return result["AccessToken"] if result else None

    def manage(self, action, status=200, **kwargs):
        return self.call("/api/admin/users", {"action": action, **kwargs}, status=status)

    def members(self):
        return {m["username"]: m for m in self.call("/api/admin/users")["users"]}

    def views(self, token):
        return {i["Name"] for i in self.jf.request("/UserViews", token=token)["Items"]}

    def restart(self):
        self.compose("restart", "movies")
        self.compose("up", "--no-build", "--wait")
        self.address = self.compose("port", "movies", "47919", capture=True)

    def release(self, cookie, query="Orchard Test"):
        rows = self.call("/api/search", {"q": query}, cookie)
        assert len(rows) == 1
        return rows[0]["id"]

    def finish(self, job):
        (self.data.parent / "fixture/release").touch()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            row = next(j for j in self.call("/api/jobs")["jobs"] if j["id"] == job)
            if row["state"] == "done":
                return row
            time.sleep(.5)
        raise AssertionError((row["state"], row["progress"], self.compose("logs", "--tail", "4", "fixture", capture=True)))

    def wait_stage(self, cookie, stage, timeout=70):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row, = self.call("/api/requests", cookie=cookie)
            if row["stage"] == stage:
                return row
            time.sleep(.5)
        raise AssertionError((stage, row["stage"], row["error"]))

    def playback(self, item, token):
        conn = http.client.HTTPConnection(self.tv, timeout=20)
        try:
            conn.request("GET", f"/Videos/{item}/stream?static=true",
                         headers={"X-Emby-Token": token, "Range": "bytes=0-2047"})
            response = conn.getresponse()
            assert response.status == 206, response.status
            assert response.read() == (self.data.parent / "fixture/sample.mp4").read_bytes()[:2048]
        finally:
            conn.close()


def stream_recovery(stack, browser):
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = stack.admin.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    page.clock.install(time="2026-01-01T00:00:00Z")
    page.clock.pause_at("2026-01-01T00:01:00Z")
    # The app asks for the version when it receives a live snapshot.
    with page.expect_request("**/api/version"):
        page.goto("/")
    warning = page.locator("header [role=status]")
    downloads = page.get_by_role("link", name="Library", exact=True)
    search = page.get_by_role("link", name="Search", exact=True)

    # A proxy outage can take out both EventSource and the session probe.
    page.route("**/api/events", lambda route: route.fulfill(status=502))
    page.route("**/api/me", lambda route: route.fulfill(status=502))
    with page.expect_request("**/api/me"):
        downloads.click()
    for delay in (1000, 2000):
        with page.expect_request("**/api/me"):
            page.clock.fast_forward(delay)
        expect(warning).to_be_hidden()
    page.clock.fast_forward(2000)
    expect(warning).to_have_text("Connection lost. Reconnecting…")
    page.unroute("**/api/events")
    with page.expect_request("**/api/version"):
        page.clock.fast_forward(2000)
    expect(warning).to_be_hidden()

    # Leaving a page during backoff must cancel its retry and warning.
    page.route("**/api/events", lambda route: route.fulfill(status=502))
    with page.expect_request("**/api/me"):
        search.click()
    page.unroute("**/api/events")
    with page.expect_request("**/api/version"):
        downloads.click()
    events = []
    page.on("request", lambda r: events.append(r.url) if r.url.endswith("/api/events") else None)
    page.clock.fast_forward(10000)
    expect(warning).to_be_hidden()
    assert not events, events

    page.unroute("**/api/me")
    page.route("**/api/me", lambda route: route.fulfill(status=401))
    page.route("**/api/events", lambda route: route.fulfill(status=401))
    search.click()
    page.wait_for_url("/login")
    page.close()
    print("Passed: event stream backoff, delayed warning, recovery, navigation and session expiry")


def mobile_navigation(page):
    nav = page.get_by_role("navigation", name="Main")
    toggle = nav.get_by_role("button", name="Main menu")
    links = nav.get_by_role("link")
    page.set_viewport_size({"width": 320, "height": 640})
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(links).to_have_count(0)
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(links).to_have_text(["Search", "Library", "Watch on TV", "Account"])
    expect(nav.locator('[aria-current="page"]')).to_have_text("Search")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("Tab")
    expect(links.first).to_be_focused()
    page.keyboard.press("Escape")
    expect(toggle).to_be_focused()
    expect(links).to_have_count(0)
    toggle.click()
    # Mobile WebKit can omit the click when tapping empty space.
    page.locator("header").dispatch_event("pointerdown")
    expect(links).to_have_count(0)
    toggle.click()
    page.keyboard.press("Shift+Tab")
    expect(links).to_have_count(0)
    toggle.click()
    nav.get_by_role("link", name="Library").click()
    expect(page.locator("main h1")).to_have_text("My Library")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(nav.locator('[aria-current="page"]')).to_have_text("Library")
    nav.get_by_role("link", name="Library").click()
    expect(links).to_have_count(0)
    toggle.click()
    page.set_viewport_size({"width": 1280, "height": 800})
    expect(toggle).to_be_hidden()
    expect(links).to_have_count(4)
    expect(nav.locator("button")).to_have_attribute("aria-expanded", "false")


def accounts(stack, browser):
    alice, bob = secrets.token_urlsafe(6), secrets.token_urlsafe(6)
    outsider = stack.jf.request("/Users/New", {"Name": "outsider", "Password": secrets.token_hex(24)},
                                token=stack.key)
    policy = outsider["Policy"]
    path = f"/Users/{outsider['Id']}/Policy"
    policy["EnableAllFolders"] = True
    stack.jf.request(path, policy, token=stack.key)
    denied = stack.manage("create", 409, username="alice", password=alice)
    assert "outsider" in denied["error"]["message"], denied
    assert not stack.jf.request("/Library/VirtualFolders", token=stack.key)
    assert stack.jf.request(f"/Users/{outsider['Id']}", token=stack.key)["Policy"]["EnableAllFolders"]
    policy["EnableAllFolders"] = False
    policy["EnabledFolders"] = []
    stack.jf.request(path, policy, token=stack.key)
    stack.restart()
    pending = stack.members()["alice"]
    assert pending["stage"] == "pending"
    stack.manage("repair", id=pending["id"], password=alice)
    stack.manage("repair", id=pending["id"])
    alice_session = stack.login("alice", alice)
    first = stack.jf_login("alice", alice)
    assert stack.views(first) == {"alice Movies", "alice TV"}
    stack.call("/api/admin/users", cookie=alice_session, status=403)
    stack.call("/api/admin/users", {"action": "create"}, alice_session, 403)

    page = browser.new_page(base_url="http://" + stack.address)
    api_requests = []

    def record_api(request):
        if "/api/" in request.url:
            api_requests.append(request.url)

    page.on("request", record_api)
    page.goto("/login")
    expect(page.locator("#root #signin")).to_be_visible()
    page.remove_listener("request", record_api)
    assert not api_requests, api_requests
    page.fill("#signin [name=username]", "drew")
    page.fill("#signin [name=password]", stack.password)
    page.click("#signin button")
    page.wait_for_url("/")
    # Signed-in pages share the same WASM instance, including history navigation.
    page.wait_for_selector("nav")
    with page.expect_response(lambda r: r.url.endswith("/api/auth/setup") and r.request.method == "POST") as saved:
        page.get_by_role("button", name="Set up my TV").click()
    assert saved.value.ok
    page.wait_for_url("/tv")
    expect(page.locator("main code")).to_have_text("http://" + stack.tv)
    expect(page.get_by_text("3. Sign in as drew")).to_be_visible()
    assert stack.call("/api/auth/setup")["welcomed"]
    assert not stack.call("/api/auth/setup", cookie=alice_session)["welcomed"]
    with page.expect_response("**/api/auth/setup"):
        page.goto("/")
    expect(page.locator("#welcome")).to_have_count(0)
    page.evaluate("window.sameDocument = true")
    mobile_navigation(page)
    page.get_by_role("link", name="Account", exact=True).click()
    expect(page.get_by_role("tab")).to_have_text(["Overview", "Security", "Members", "Server"])
    expect(page.get_by_role("tabpanel")).to_have_accessible_name("Overview")
    expect(page.locator("#usage")).to_be_visible(timeout=20000)
    expect(page.locator("#change")).to_be_hidden()
    expect(page.locator("#members")).to_be_hidden()
    page.go_back()
    expect(page.locator("main h1")).to_have_text("My Library")
    page.go_forward()
    page.set_viewport_size({"width": 320, "height": 800})
    overview = page.get_by_role("tab", name="Overview")
    overview.press("End")
    expect(page.get_by_role("tab", name="Server", selected=True)).to_be_focused()
    expect(page.get_by_role("tabpanel")).to_have_accessible_name("Server")
    expect(page.locator("#health")).to_contain_text("connected", timeout=20000)
    expect(page.locator("#resources h2")).to_have_text(["Storage", "Downloads", "Streaming"])
    page.get_by_role("button", name="Refresh activity").click()
    expect(page.locator("#logout")).to_be_enabled(timeout=20000)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate("window.sameDocument")
    page.get_by_role("tab", name="Server").press("Home")
    expect(overview).to_be_focused()
    overview.press("ArrowRight")
    expect(page.get_by_role("tab", name="Security", selected=True)).to_be_focused()
    expect(page.locator("#sessions")).to_contain_text("This browser")
    page.fill("#change [name=current]", "current")
    page.fill("#change [name=next]", "first")
    page.fill("#change [name=confirm]", "second")
    page.click("#change button")
    expect(page.locator("#status")).to_have_text("New passwords do not match.")
    page.get_by_role("tab", name="Members").click()
    expect(page.locator("#status")).to_be_empty()
    expect(page.locator("#create")).to_be_hidden()
    alice_row = page.locator("#members li").filter(has_text="alice")
    expect(alice_row.locator("summary").first).to_contain_text("used")
    expect(alice_row.get_by_text("Disable", exact=True)).to_be_hidden()
    alice_row.locator("strong").click()
    expect(alice_row.get_by_text("Disable", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("summary").filter(has_text="Create member").click()
    page.fill("#create [name=username]", "bob")
    page.get_by_role("tab", name="Overview").click()
    page.get_by_role("tab", name="Members").click()
    expect(page.locator("#create [name=username]")).to_have_value("bob")
    page.fill("#create [name=password]", bob)
    page.click("#create button")
    expect(page.locator("#status")).to_contain_text("bob can now sign in", timeout=30000)
    page.close()
    members = stack.members()
    assert len(members) == 3 and len(stack.jf.request("/Library/VirtualFolders", token=stack.key)) == 4
    for name in ("alice", "bob"):
        m = members[name]
        assert m["enabled"] and m["stage"] == "ready" and m["role"] == "user"
        policy = stack.jf.request("/Users/" + m["remote"], token=stack.key)["Policy"]
        assert not policy["EnableAllFolders"] and not policy["EnableContentDeletion"]
        assert not policy["EnableVideoPlaybackTranscoding"] and policy["MaxActiveSessions"] == 16
        assert set(policy["EnabledFolders"]) == {m["movies"], m["tv"]}
        for sub in ("movies", "tv"):
            assert (stack.data / "data/libraries" / m["id"] / sub).is_dir()
    assert stack.views(first) == {"alice Movies", "alice TV"}
    second = stack.jf_login("bob", bob)
    assert stack.views(second) == {"bob Movies", "bob TV"}
    user_path = "/Users/" + members["bob"]["remote"]
    saved = stack.jf.request(user_path, token=stack.key)["Policy"]
    stack.jf.request(user_path + "/Policy", dict(saved, EnableAllFolders=True), token=stack.key)
    message = stack.manage("repair", 409, id=members["bob"]["id"])
    assert "bob" in message["error"]["message"]
    assert stack.jf.request(user_path, token=stack.key)["Policy"]["EnableAllFolders"]
    stack.jf.request(user_path + "/Policy", saved, token=stack.key)
    bob_session = stack.login("bob", bob)
    stack.manage("disable", 409, id=members["drew"]["id"])
    stack.manage("delete", 409, id=members["alice"]["id"], username="alice")
    stack.manage("disable", id=members["alice"]["id"])
    stack.call("/api/auth/me", cookie=alice_session, status=401)
    assert stack.jf.request("/UserViews", token=first, check=True) is None
    assert stack.jf_login("alice", alice) is None
    assert stack.call("/api/auth/me", cookie=bob_session)["username"] == "bob"
    stack.manage("enable", id=members["alice"]["id"])
    old = stack.login("alice", alice)
    first = stack.jf_login("alice", alice)
    stack.manage("revoke", id=members["alice"]["id"])
    stack.call("/api/auth/me", cookie=old, status=401)
    assert stack.jf.request("/UserViews", token=first, check=True) is None
    alice = secrets.token_urlsafe(20)
    stack.manage("password", id=members["alice"]["id"], password=alice)
    assert stack.login("alice", alice)
    assert stack.views(stack.jf_login("alice", alice)) == {"alice Movies", "alice TV"}
    print("Passed: browser provisioning, conflict protection, restart, isolation, disable, enable, revocation and reset")
    return alice, bob


def movie_rows(stack, browser, alice, bob, one, extra):
    job = one["id"]
    item = {"id": job, "file": extra, "title": "tt9999903"}
    stack.call("/api/requests/match", item, bob, 404)
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = alice.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    # The offline fixture has title details but no search provider.
    page.route("**/api/titles?*", lambda route: route.fulfill(json={
        "titles": [{"id": item["title"], "name": "Another Orchard", "year": 2025, "kind": "film"}]}))
    page.goto("/library")
    row = page.locator(f'[data-file="{job}/{extra}"]')
    row.get_by_role("button", name="Source").click()
    row.get_by_role("button", name="Match movie").click()
    row.get_by_role("button", name="Search", exact=True).click()
    row.get_by_role("button", name="Another Orchard").click()
    expect(row.get_by_text("Another Orchard (2025)", exact=True)).to_be_visible()
    assert not stack.call("/api/requests", cookie=bob)[0]["matched"]
    for path in ("/library", "/downloads"):
        page.goto(path)
        expect(row.get_by_text("Another Orchard (2025)", exact=True)).to_be_visible()
        expect(row.get_by_role("link", name="Watch", exact=True)).to_have_attribute("href", f"/watch/{job}?file={extra}")
        row.get_by_role("button", name="Source").click()
        expect(row.get_by_text(job, exact=True)).to_be_visible()
        for width in (320, 1280):
            page.set_viewport_size({"width": width, "height": 800})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (path, width)
        if path == "/downloads":
            page.wait_for_url("**/library?filter=downloading")
            expect(page.locator("#library li[data-file]")).to_have_count(2)
            expect(page.locator("main details")).to_have_count(0)
            expect(page.get_by_role("button", name="Cancel download")).to_have_count(2)
            expect(page.get_by_role("button", name="Pause")).to_have_count(0)
            row.get_by_role("button", name="Clear match").click()
            expect(row.get_by_role("button", name="Match movie")).to_be_visible()
    page.close()

    # Pin a real release through the film page while the other account keeps
    # the same job as a raw torrent. Re-request it with automatic selection.
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = bob.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    page.goto("/title/tt9999902?sources=tt9999902")
    origin = page.url
    add = page.get_by_role("button", name="Add to Library", exact=True)
    # Fail automatic selection so the user can retry with a specific release.
    def check_adding(route):
        pending = page.locator('button[aria-busy="true"]').filter(has_text="Adding…")
        expect(pending).to_be_disabled()
        expect(pending.get_by_role("status", name="Loading")).to_be_visible()
        expect(page.locator("#status")).to_have_count(0)
        route.fulfill(
            content_type="application/x-ndjson",
            body='{"type":"failed","error":{"code":"none","message":"No sources available."},"tried":[]}\n',
        )

    page.route("**/api/title/play", check_adding, times=1)
    with page.expect_request("**/api/title/play") as automatic:
        add.click()
    assert automatic.value.post_data_json == {"video": "tt9999902", "intent": "library"}
    expect(page.locator("#request")).to_have_count(0)
    expect(page.locator("#status")).to_have_text("No sources available.")
    expect(add).to_be_enabled()
    expect(page.get_by_role("button", name="Bookmark", exact=True)).to_be_visible()
    with page.expect_request("**/api/title/play") as request:
        page.get_by_role("button", name="Add to Library from this source").first.click(timeout=15000)
    assert request.value.post_data_json["source"]
    assert request.value.post_data_json["intent"] == "library"
    expect(page.locator("#request")).to_have_count(0)
    assert page.url == origin
    expect(page.get_by_role("link", name="✓ In Library")).to_be_visible(timeout=30000)
    for path in ("/library", "/downloads"):
        page.goto(path)
        poster = page.locator('[data-file] img')
        expect(poster).to_be_visible()
        expect(poster).to_have_js_property("naturalWidth", 1)
        expect(page.get_by_text("Orchard Test (2025)", exact=True).first).to_be_visible()
    page.close()
    played = stack.call("/api/title/play", {"video":"tt9999902", "intent":"both"}, bob)
    assert played["play"]["id"] == job
    assert not any(r.get("card") for r in stack.call("/api/requests", cookie=alice))
    print("Passed: per-file source controls, private matching, pinned and automatic downloads, posters and mobile layout")


def download(stack, browser, passwords, phase):
    alice = stack.login("alice", passwords[0])
    bob = stack.login("bob", passwords[1])
    release = stack.release(alice)
    assert stack.release(bob) == release
    context = browser.new_context(base_url="http://" + stack.address)
    key, value = alice.split("=", 1)
    context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    page = context.new_page()

    # Title requests stream progress before the outcome. Avoid external title sources.
    def no_sources(route):
        assert route.request.post_data_json == {"video": "tt0063350", "intent": "both"}
        events = [
            {"type": "searched", "found": 0, "sources": []},
            {"type": "failed", "error": {"code": "none", "message": "No sources available."}, "tried": []},
        ]
        route.fulfill(content_type="application/x-ndjson", body="".join(json.dumps(e) + "\n" for e in events))

    page.route("**/api/title/play", no_sources)
    page.goto("/library?video=tt0063350")
    page.click("#both")
    expect(page.locator("#request [role=alert]")).to_have_text("No sources available.")
    expect(page.locator("#keep")).to_be_enabled()
    page.get_by_role("button", name="Cancel").click()
    expect(page.locator("#request")).to_have_count(0)
    page.unroute("**/api/title/play", no_sources)
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        page.goto("/library?ref=" + quote(release))
        request = page.locator("#request").bounding_box()
        assert abs(request["x"] * 2 + request["width"] - width) <= 2 and request["x"] > 0
        assert abs(request["y"] * 2 + request["height"] - 800) <= 2
        assert page.locator("#request").evaluate("d => d.scrollWidth <= d.clientWidth")
        keep = page.locator("#keep").bounding_box()
        both = page.locator("#both").bounding_box()
        assert keep["x"] == both["x"] and keep["width"] == both["width"]
        assert keep["height"] >= 44 and keep["y"] + keep["height"] < both["y"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate("window.sameDocument = true")
    page.click("#keep")
    page.wait_for_url("/library")
    expect(page.locator("#request")).to_have_count(0)
    expect(page.locator("#library li")).to_have_count(1, timeout=30000)
    expect(page.locator("#library li")).to_contain_text("Downloading To Jellyfin ·")
    expect(page.locator("#library [data-jellyfin]")).to_have_count(0)
    expect(page.get_by_text("Open in Jellyfin")).to_have_count(0)
    expect(page.locator("#status")).to_contain_text("Added to Library")
    page.get_by_role("link", name="Ready 0").click()
    expect(page.locator("#library li")).to_have_count(0)
    page.get_by_role("link", name="Downloading 1").click()
    expect(page.locator("#library li")).to_have_count(1)
    page.get_by_role("link", name="Account", exact=True).click()
    expect(page.locator("#usage")).to_contain_text("pending downloads")
    expect(page.get_by_role("tab")).to_have_text(["Overview", "Security"])
    expect(page.locator("#admin")).to_have_count(0)
    expect(page.get_by_role("link", name="Transfers")).to_have_count(0)
    expect(page.locator("#resources")).to_have_count(0)
    page.get_by_role("tab", name="Overview").press("ArrowLeft")
    expect(page.get_by_role("tab", name="Security", selected=True)).to_be_focused()
    expect(page.locator("#change")).to_be_visible()
    page.go_back()
    expect(page.locator("#library li")).to_have_count(1)
    expect(page.locator("#request")).to_have_count(0)
    assert page.evaluate("window.sameDocument")
    context.close()
    one, = stack.call("/api/requests", cookie=alice)
    job = one["id"]
    assert one["intent"] == "library" and one["stage"] == "downloading"
    assert not stack.call("/api/requests", cookie=bob)
    stack.call("/api/requests/cancel", {"id": job, "file": one["file"]}, bob, 404)
    play = stack.call("/api/play", {"ref": release, "file": one["file"]}, bob)
    assert play["id"] == job and stack.call("/api/requests", cookie=bob)[0]["intent"] == "stream"
    stream = browser.new_page(base_url="http://" + stack.address)
    key, value = bob.split("=", 1)
    stream.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    stream.goto("/library")
    stream.locator("main summary").click()
    with stream.expect_request("**/api/play") as promotion:
        stream.get_by_role("button", name="Add to Library").click()
    assert promotion.value.post_data_json == {"ref": job, "file": one["file"], "intent": "library"}
    expect(stream.locator("#request")).to_have_count(0)
    expect(stream.locator("#library li")).to_have_count(1)
    stream.close()
    extra = 2 if one["file"] == 0 else 0
    stack.call("/api/play", {"ref": release, "file": extra, "intent": "both"}, alice)
    assert len(stack.call("/api/requests", cookie=alice)) == 2
    movie_rows(stack, browser, alice, bob, one, extra)
    stack.call("/api/requests/cancel", {"id": job, "file": extra}, alice)
    assert len(stack.call("/api/requests", cookie=alice)) == 1
    assert len(stack.call("/api/jobs")["jobs"]) == 1
    stack.restart()
    for who in (alice, bob):
        row, = stack.call("/api/requests", cookie=who)
        assert row["intent"] == "library" and row["id"] == job
        if who == bob:
            assert row["card"]["id"] == "tt9999902" and row["card"]["name"] == "Orchard Test"
    if phase >= 7:
        stack.call("/api/requests/cancel", {"id": job, "file": one["file"]}, bob)
        assert not list((stack.data / "data/libraries").rglob("*.mp4"))
        stack.compose("stop", "jellyfin")
    stack.finish(job)
    for who in ([alice] if phase >= 7 else [alice, bob]):
        row, = stack.call("/api/requests", cookie=who)
        assert row["verified"] == row["size"] > 0
    print("Passed: real peer, search, browser download, shared selection, promotion, cancellation and restart")
    return alice, bob, row


def admin_downloads(stack, browser, movie):
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = stack.admin.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    page.goto("/account")
    page.get_by_role("link", name="Transfers").click()
    page.wait_for_url("/transfers")
    others = page.locator("main details")
    summary = others.locator("summary")
    expect(summary).to_have_text("Other downloads (1)")
    expect(page.locator('nav a[href="/library"]')).to_have_text("Library")
    expect(page.get_by_text("You have no downloads yet.")).to_be_visible()
    expect(others.locator("li")).to_be_hidden()
    summary.press("Enter")
    expect(others.get_by_role("button", name="Remove", exact=True)).to_be_visible()

    # A new personal request should leave the expanded list open through a poll.
    own = stack.call("/api/play", {"ref": stack.release(stack.admin, "Copper"), "intent": "library"})
    expect(page.locator(f'main > ul [data-file^="{own["id"]}/"]')).to_be_visible(timeout=10000)
    expect(others.locator("li")).to_be_visible()
    page.reload()
    expect(summary).to_be_visible()
    expect(others.locator("li")).to_be_hidden()

    # Joining Bob's transfer moves it into the personal list without duplicating it.
    stack.call("/api/play", {"ref": movie["id"], "file": movie["file"]})
    expect(page.locator("main > ul > li")).to_have_count(2, timeout=10000)
    expect(others).to_have_count(0)
    page.close()
    print("Passed: admin download groups, keyboard disclosure, live updates and shared transfers")


def imports(stack, browser, passwords, alice, bob, movie):
    assert stack.wait_stage(alice, "failed")["error"]
    if int(sys.argv[1]) >= 10:
        service = stack.compose("ps", "-q", "movies", capture=True)
        stack.call("/healthz/imports", cookie="", status=303)
        result = subprocess.run(["docker","run","--rm",f"--network=container:{service}","--user",f"{os.getuid()}:{os.getgid()}",
            "-v",f"{dev.ROOT}/deploy/ops.py:/ops.py:ro",
            "-v",f"{stack.data}/data/libraries:/media:ro","python:3.13-alpine","python","-B","/ops.py","check"],
            text=True,capture_output=True)
        assert result.returncode == 1 and json.loads(result.stdout)["failed_imports"] == 1
        print("Passed: monitor reported failed import during Jellyfin outage")
    stack.compose("up", "--wait", "jellyfin")
    stack.tv = stack.compose("port", "jellyfin", "8096", capture=True)
    stack.jf = Jellyfin(stack.tv)
    stack.restart()
    item = stack.wait_stage(alice, "available")
    assert item["item"] and item["url"].endswith("id=" + item["item"])
    members = stack.members()
    library = stack.data / "data/libraries"
    video, = (library / members["alice"]["id"]).rglob("*.mp4")
    caption, = (library / members["alice"]["id"]).rglob("*.srt")
    assert video.name == "Orchard Test (2025).mp4" and video.parent.name == video.stem
    assert caption.stat().st_nlink == 2 and video.stat().st_nlink == 2
    a, b = (stack.jf_login(name, password) for name, password in zip(("alice", "bob"), passwords))
    query = "/Items?recursive=true&includeItemTypes=Movie"
    assert stack.jf.request(query, token=b)["Items"] == []
    stack.playback(item["item"], a)
    stack.call("/api/play", {"ref": stack.release(bob), "file": movie["file"], "intent": "library"}, bob)
    second = stack.wait_stage(bob, "available")
    assert item["item"] != second["item"]
    other, = (library / members["bob"]["id"]).rglob("*.mp4")
    assert other.samefile(video) and video.stat().st_nlink == 3
    if int(sys.argv[1]) >= 9:
        usage = stack.call("/api/usage")
        total = video.stat().st_size + caption.stat().st_size
        assert usage["physical"] == total and usage["allocated"] > 0, usage
        for cookie in [alice, bob]:
            own = stack.call("/api/usage", cookie=cookie)
            assert own["logical"] == total and "users" not in own and "free" not in own
        print("Passed: full logical charges per account, one physical import, private usage")
    for token, row in [(a, item), (b, second)]:
        visible, = stack.jf.request(query, token=token)["Items"]
        assert visible["Id"] == row["item"]
        stack.playback(row["item"], token)
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = bob.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    page.goto("/library")
    expect(page.locator('[data-jellyfin="available"]')).to_have_text("Ready in Jellyfin")
    expect(page.get_by_text("Open in Jellyfin")).to_have_attribute("href", second["url"])
    # A complete file may still be waiting for Jellyfin, or need recovery.
    for stage in ("scanning", "failed"):
        sample = dict(second, stage=stage, error="fixture failure" if stage == "failed" else "")
        page.route("**/api/requests", lambda route: route.fulfill(json=[sample]))
        page.reload()
        expect(page.locator("#library li")).to_have_count(1)
        expect(page.get_by_text("Open in Jellyfin")).to_have_count(0)
        expect(page.get_by_role("link", name="Ready 0")).to_be_visible()
        if stage == "scanning":
            expect(page.get_by_text("Adding to Jellyfin…")).to_be_visible()
            expect(page.locator('[data-jellyfin="adding"] .animate-spin')).to_be_visible()
        else:
            expect(page.locator('[data-jellyfin="failed"] svg')).to_be_visible()
            page.get_by_role("link", name="Issues 1").click()
            expect(page.get_by_role("button", name="Retry")).to_be_visible()
            page.get_by_role("button", name="Source").click()
            expect(page.get_by_text("fixture failure")).to_be_visible()
        page.unroute("**/api/requests")
    page.close()
    # A same-name file, even with the same length, must never be overwritten.
    original = video.read_bytes()
    video.unlink()
    video.write_bytes(bytes(len(original)))
    stack.call("/api/requests/retry", {"id": movie["id"], "file": movie["file"]}, alice)
    assert stack.wait_stage(alice, "failed")["error"]
    assert video.read_bytes() == bytes(len(original)) and other.read_bytes() == original
    video.unlink()
    stack.call("/api/requests/retry", {"id": movie["id"], "file": movie["file"]}, alice)
    assert stack.wait_stage(alice, "available")["item"] == item["item"]
    assert video.stat().st_nlink == 3
    print("Passed: outage recovery, private Jellyfin playback, one inode, subtitles, retry and browser link")
    return video, other, b, second, item["item"]


def eventually(condition, description, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(.5)
    raise AssertionError(description)


def cleanup(stack, browser, alice, bob, movie, video, other, token, second, first_id):
    source, = (stack.data / "data/data/plays").rglob(video.name)
    assert source.samefile(video)
    source.unlink()
    stack.restart()
    eventually(lambda: source.exists() and source.samefile(other), "restore source from surviving link")
    video.unlink()
    stack.restart()
    eventually(lambda: video.exists() and video.samefile(other), "repair missing private import")
    identity = stack.members()["alice"]["id"]
    preview = "/api/admin/cleanup?id=" + identity
    stack.call(preview, cookie=bob, status=403)
    impact = stack.call(preview)
    assert impact["shared"] == 1 and impact["links"] == 2 and impact["requests"] == 1, impact
    assert source.stat().st_nlink == 3
    # Exercise explicit replacement with a second verified video in the same torrent.
    stack.call("/api/play", {"ref": stack.release(alice), "file": 2, "intent": "library"}, alice)
    def both_ready():
        rows = stack.call("/api/requests", cookie=alice)
        return len(rows) == 2 and all(row["stage"] == "available" for row in rows)
    eventually(both_ready, "two ready movies", 80)
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = alice.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    # Same displayed title, two separate copies and two exact file links.
    copies = stack.call("/api/requests", cookie=alice)
    for entry in copies:
        stack.call("/api/requests/match", {"id": entry["id"], "file": entry["file"], "title": "tt9999902"}, alice)
    page.goto("/library?filter=ready")
    expect(page.get_by_role("link", name="Save to device")).to_have_count(2)
    for entry in copies:
        path = f'{entry["id"]}/{entry["file"]}'
        row = page.locator(f'[data-file="{path}"]')
        save = row.get_by_role("link", name="Save to device")
        expect(save).to_have_attribute("download", entry["name"].split("/")[-1])
        assert save.get_attribute("href").startswith("/" + path + "/")
        expect(row.get_by_text("Orchard Test (2025)", exact=True).first).to_be_visible()
    page.goto("/library")
    row = page.locator(f'#library [data-file="{movie["id"]}/{movie["file"]}"]')
    row.get_by_role("button", name="Source").click()
    choice = row.locator("select")
    choice.select_option(index=1)
    choice.focus()
    selected = choice.input_value()
    with page.expect_response("**/api/requests", timeout=10000):
        pass
    expect(choice).to_be_focused()
    expect(choice).to_have_value(selected)
    page.once("dialog", lambda dialog: dialog.accept())
    row.get_by_role("button", name="Replace").click()
    expect(page.locator("#library li")).to_have_count(1)
    page.close()
    def unlisted(item):
        return not stack.jf.request("/Items?recursive=true&ids=" + item, token=stack.key)["Items"]

    eventually(lambda: unlisted(first_id), "remove Alice's Jellyfin entry", 10)
    assert not video.parent.exists()
    stack.restart()
    assert other.samefile(source) and source.stat().st_nlink == 2
    stack.playback(second["item"], token)
    stack.manage("disable", id=identity)
    stack.compose("stop", "jellyfin")
    stack.manage("delete", 409, id=identity, username="alice")
    stack.restart()
    stack.tv = stack.compose("port", "jellyfin", "8096", capture=True)
    stack.jf = Jellyfin(stack.tv)
    eventually(lambda: "alice" not in stack.members(), "resume account deletion")
    eventually(lambda: not list(video.parent.parent.rglob("*.mp4")), "finish private cleanup")
    stack.playback(second["item"], token)
    # A nonempty directory must survive, and a scan must still retire the missing movie.
    keep = other.parent / "notes.txt"
    keep.write_text("keep")
    stack.call("/api/requests/cancel", {"id": movie["id"], "file": movie["file"]}, bob)
    stack.restart()
    eventually(lambda: unlisted(second["item"]), "rescan Bob's nonempty movie folder")
    assert keep.read_text() == "keep"
    try:
        eventually(lambda: not other.exists() and not source.exists(), "release last source and link", 25)
    except AssertionError:
        print("Paths remaining:", other.exists(), source.exists(), stack.snapshot(), flush=True)
        log = stack.compose("logs", "--tail", "40", "movies", capture=True)
        print([line for line in log.splitlines() if "folder" in line or "cleanup" in line], flush=True)
        raise
    assert not stack.call("/api/jobs")["jobs"]
    assert not list((stack.data / "data").rglob("*.mp4"))
    assert not list((stack.data / "data").rglob("*.srt"))
    print("Passed: recovery of missing files, dry run, browser replacement, interrupted deletion and reclamation")


def resources(stack, browser, bob):
    (stack.data.parent / "fixture/release").unlink()
    member = stack.members()["bob"]
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = stack.admin.split("=", 1)
    page.context.add_cookies([{"name":key, "value":value, "url":"http://" + stack.address}])
    page.goto("/account")
    page.get_by_role("tab", name="Server").click()
    expect(page.locator("#resources")).to_contain_text("imported media")
    page.get_by_role("tab", name="Members").click()
    page.locator("#members").get_by_text("bob", exact=True).click()
    page.get_by_text("Download limits", exact=True).click()
    page.locator("[name=allowed]").uncheck()
    page.get_by_text("Save limits", exact=True).click()
    expect(page.locator("#members")).to_contain_text("downloads disabled")
    page.close()
    refs = [stack.release(bob, name) for name in ("Copper", "Willow", "Hilltop", "Meadow")]
    assert len(set(refs)) == 4
    def add(ref, status=200, cookie=bob):
        return stack.call("/api/play", {"ref":ref, "intent":"library"}, cookie, status)
    add(refs[0], 403)
    stack.call("/api/play", {"ref":"http://fixture:8123/0.torrent"}, status=403)
    stack.manage("limits", id=member["id"], quota=1, downloads=True)
    add(refs[0], 413)
    stack.manage("defaults", id=member["id"])
    def configure(**env):
        os.environ.update({f"DREWH_{k}":str(v) for k,v in env.items()})
        stack.compose("up", "--no-build", "--wait", "movies")
        stack.address = stack.compose("port", "movies", "47919", capture=True)
    configure(RESERVE_BYTES=9007199254740991, USER_STREAMS=2)
    add(refs[0], 507)
    configure(RESERVE_BYTES=10737418240, MAX_BYTES=10)
    add(refs[0], 413)
    assert not stack.call("/api/jobs")["jobs"]
    configure(MAX_BYTES=53687091200, USER_DOWNLOADS=1, DOWNLOADS=2, DOWNLOAD_BPS=1048576, CONVERSIONS=0)
    length = (stack.data.parent / "fixture/sample.mp4").stat().st_size
    stack.manage("limits", id=member["id"], quota=length + 4096, downloads=True)
    def race(ref):
        try:
            add(ref)
            return True
        except AssertionError as e:
            if e.args[0][1] != 413:
                raise
            return False
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(race, refs[:2]))
    assert sum(results) == 1, results
    assert len(stack.call("/api/jobs")["jobs"]) == 1
    stack.manage("defaults", id=member["id"])
    add(refs[results.index(False)])
    def counts():
        u = stack.call("/api/usage")
        return u["active"], u["queued"]
    eventually(lambda: counts() == (1, 1), "user queue")
    for ref in refs[2:]:
        add(ref, cookie=stack.admin)
    eventually(lambda: counts() == (2, 2), "global queue")
    stack.restart()
    eventually(lambda: counts() == (2, 2), "persistent queues")
    u = stack.call("/api/usage")
    assert u["pending"] >= 4 * length and u["limits"]["bandwidth"] == 1048576, u
    row = stack.call("/api/requests", cookie=bob)[0]
    stack.call(f"/api/stream?id={row['id']}&file={row['file']}", cookie=bob, status=429)
    if int(sys.argv[1]) >= 10:
        url = f"/{row['id']}/{row['file']}/test.mp4"
        sockets = []
        for _ in range(2):
            conn = http.client.HTTPConnection(stack.address, timeout=15)
            conn.request("GET", url, headers={"Cookie":bob, "Range":"bytes=0-99"})
            response = conn.getresponse()
            assert response.status == 206
            sockets.append((conn,response))
        stack.call(url, cookie=bob, status=429)
        stack.manage("disable", id=member["id"])
        for conn, response in sockets:
            try:
                response.read()
                raise AssertionError("Disabled account kept its stream")
            except http.client.IncompleteRead as e:
                assert not e.partial
            finally:
                conn.close()
        eventually(lambda: stack.call("/api/usage")["streams"] == 0, "stream slots released")
        stack.call("/api/jobs",cookie=bob,status=401)
        stack.manage("enable", id=member["id"])
        print("Passed: simultaneous playback limit, disable during playback, stream termination and slot release")
    (stack.data.parent / "fixture/release").touch()
    eventually(lambda: all(j["state"] == "done" for j in stack.call("/api/jobs")["jobs"]), "queue drains", 90)
    print("Passed: Chrome limits, permission, disk reserve, size, quota race, bandwidth configuration, conversion cap and queues")


def season_layouts(stack, browser, cookie):
    """Render the real UI with deterministic catalog sizes and preview responses."""
    page = browser.new_page(base_url="http://" + stack.address)
    key, value = cookie.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    title = stack.call("/api/title?id=tt9999901", cookie=cookie)
    first = title["seasons"][0]["episodes"][0]
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.route("**/api/title?id=tt9999901", lambda route: route.fulfill(json=title))
    problem = ""
    page.route("**/api/season/resolve", lambda route: route.fulfill(
        content_type="application/x-ndjson", body=json.dumps(dict(checked=0, problem=problem, plan=plan)) + "\n"))
    for n, width, height in [(8, 1280, 800), (12, 420, 740), (24, 1280, 800),
                             (50, 390, 650), (156, 320, 480)]:
        title["seasons"][0]["episodes"] = [dict(first, episode=i) for i in range(1, n+1)]
        source = dict(name="Harbor.Lights.S01.1080p.WEB-DL", quality={"hdr": False, "resolution": "1080p"},
                      episodes=[i for i in range(1, n+1) if i != 7])
        plan = dict(token="layout", total=n, saved=0, queued=0, count=n-1, bytes=12600000000,
                    gaps=["S01E07"], mappings=[source])
        page.set_viewport_size({"width": width, "height": height})
        page.goto("/title/tt9999901?season=1&tv=" + ("on" if n in (8, 156) else "off"))
        button = page.get_by_role("button", name="Add to Jellyfin")
        button.focus()
        page.keyboard.press("Enter")
        dialog = page.get_by_role("dialog")
        expect(dialog).to_contain_text("1080p · 1 source")
        expect(dialog).not_to_contain_text("new episodes air")
        if n > 24:
            expect(dialog.get_by_text("Missing: 07")).to_be_visible()
            expect(dialog.locator(".season-grid")).not_to_be_visible()
            dialog.get_by_text("Episode details").click()
            assert dialog.locator(".season-grid").evaluate("g => g.scrollHeight > g.clientHeight")
            if n == 156:
                dialog.locator(".season-grid").focus()
                page.keyboard.press("ArrowDown")
                assert dialog.locator(".season-grid").evaluate("g => g.scrollTop > 0")
        tiles = dialog.locator(".season-tile")
        expect(tiles).to_have_count(n)
        assert tiles.evaluate_all("ts => ts.every(t => t.scrollWidth <= t.clientWidth && t.tabIndex < 0)")
        if n <= 24:
            assert tiles.evaluate_all("ts => new Set(ts.map(t => t.offsetTop)).size") == (n+7)//8
        if n == 8:
            page.keyboard.press("ArrowDown")
            expect(dialog.locator("summary")).to_be_focused()
            page.keyboard.press("Enter")
        else:
            dialog.get_by_text("Sources", exact=True).click()
        expect(dialog.get_by_text(source["name"])).to_be_visible()
        assert dialog.evaluate("""d => {
            const r = d.getBoundingClientRect(), b = d.querySelector('.season-primary').getBoundingClientRect();
            return r.top >= 0 && r.bottom <= innerHeight && b.bottom <= innerHeight &&
                   b.top >= 0 && d.scrollWidth <= d.clientWidth
        }""")
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
    page.set_viewport_size({"width": 390, "height": 680})
    title["seasons"][0]["episodes"] = title["seasons"][0]["episodes"][:8]
    page.route("**/api/requests", lambda route: route.fulfill(json=rows))
    for stage, label in [("timeout", "The search timed out"), ("missing", "No matching sources found"),
                         ("quota", "Not enough storage"), ("downloading", "downloaded"),
                         ("scanning", "Waiting for Jellyfin"), ("failed", "Retry 2 episodes"),
                         ("available", "Open in Jellyfin")]:
        rows = []
        problem = "The search timed out" if stage == "timeout" else ""
        plan = dict(token="states", total=8, saved=0, queued=0, count=0, bytes=0, gaps=[], mappings=[])
        if stage == "timeout":
            plan = None
        elif stage == "missing":
            plan["gaps"] = [f"S01E{i:02}" for i in range(1,9)]
        elif stage == "quota":
            plan.update(remaining=8000000000, bytes=12600000000, count=8,
                        mappings=[dict(source, episodes=list(range(1,9)))])
        else:
            for i in range(1,9):
                state = stage if i in (5,8) else "available"
                rows.append(dict(id="ab"*20, file=i, name=f"episode{i}.mp4", intent="library", size=10000,
                                 verified=5000 if state == "downloading" else 10000, stage=state,
                                 title="tt9999901", episode={"season":1, "episode":i}, error="", matched=False,
                                 quality={"hdr":False}, release="Test", url="https://example.invalid/item"))
        page.goto("/title/tt9999901?season=1&tv=off")
        page.locator('[aria-haspopup="dialog"]').filter(has_text="Jellyfin").or_(
            page.get_by_role("button", name="View progress")).first.click()
        expect(dialog).to_contain_text(label)
        if stage == "failed":
            with page.expect_request("**/api/season/retry") as retry:
                dialog.get_by_text(label).click()
            assert retry.value.post_data_json["season"] == 1
        else:
            page.keyboard.press("Escape")
    assert not errors, errors
    page.close()
    print("Passed: season layouts at 8/12/24/50/156 episodes, mobile, keyboard and remote")


def tv_import(stack, browser):
    password = secrets.token_urlsafe(12)
    for name in ("alice", "bob"):
        stack.manage("create", username=name, password=password)
    alice, bob = (stack.login(name, password) for name in ("alice", "bob"))
    season_layouts(stack, browser, alice)
    page = browser.new_page(base_url="http://" + stack.address, viewport={"width": 390, "height": 844})
    key, value = alice.split("=", 1)
    page.context.add_cookies([{"name": key, "value": value, "url": "http://" + stack.address}])
    page.goto("/title/tt9999901?season=1")
    page.get_by_role("button", name="Add to Jellyfin").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("2 to add", timeout=30000)
    expect(dialog).to_contain_text("1 missing")
    expect(dialog).to_contain_text("1 upcoming")
    expect(dialog).to_contain_text("3 of 4 aired")
    dialog.get_by_text("Sources", exact=True).click()
    expect(dialog.locator(".season-source")).to_contain_text("01–02")
    expect(dialog).to_contain_text("1080p · 1 source")
    assert not stack.call("/api/jobs")["jobs"]
    dialog.get_by_role("button", name="Add to Jellyfin").click()
    expect(dialog.get_by_text("View in Library")).to_be_visible(timeout=15000)
    job, = stack.call("/api/jobs")["jobs"]
    assert not stack.call("/api/requests", cookie=bob)
    stack.restart()
    stack.finish(job["id"])
    page.goto("http://" + stack.address + "/library")
    group = page.get_by_text("Harbor Lights · Season 1", exact=False)
    expect(group).to_contain_text("2 of 3 ready", timeout=90000)
    group.click()
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    rows = stack.call("/api/requests", cookie=alice)
    one, two = sorted((r for r in rows if r["id"]), key=lambda r: r["episode"]["episode"])
    token = stack.jf_login("alice", password)
    query = "/Items?recursive=true&includeItemTypes=Episode"
    assert not stack.jf.request(query, token=stack.jf_login("bob", password))["Items"]
    assert len({i["SeriesId"] for i in stack.jf.request(query, token=token)["Items"]}) == 1
    stack.playback(one["item"], token)
    ask = {"title": "tt9999901", "season": 1}
    again = stack.call("/api/season/preview", ask, alice)
    assert again["saved"] == 2 and again["count"] == 0
    played = stack.call("/api/title/play", {"video": "tt9999901:1:1", "intent": "stream"}, bob)
    assert played["play"]["id"] == job["id"]
    stream, = stack.call("/api/requests", cookie=bob)
    assert stream["intent"] == "stream" and stream["file"] == one["file"]
    plan = stack.call("/api/season/preview", ask, bob)
    assert plan["count"] == 2 and plan["saved"] == 0
    stack.call("/api/season/confirm", dict(ask, token=plan["token"]), bob)
    eventually(lambda: sum(r["stage"] == "available" for r in stack.call("/api/requests", cookie=bob)) == 2,
               "second user's private season", 90)
    assert len(stack.call("/api/jobs")["jobs"]) == 1
    bob_token = stack.jf_login("bob", password)
    copies = stack.jf.request(query, token=bob_token)["Items"]
    assert len(copies) == 2 and all(i["Id"] not in {one["item"], two["item"]} for i in copies)
    stack.call("/api/requests/cancel", {"id": two["id"], "file": two["file"]}, alice)
    eventually(lambda: [i["Id"] for i in stack.jf.request(query, token=token)["Items"]] == [one["item"]],
               "Jellyfin removed only episode two")
    stack.playback(one["item"], token)
    assert len(stack.jf.request(query, token=bob_token)["Items"]) == 2
    print("Passed: season preview, gap, one shared job, restart, private TV playback and sibling-safe removal")


def exercise(compose, data):
    stack = Stack(compose, data)
    with sync_playwright() as automation:
        browser = automation.chromium.launch(channel="chrome", executable_path=os.getenv("CHROME_BIN"))
        if sys.argv[1] == "tv":
            tv_import(stack, browser)
            browser.close()
            return
        stream_recovery(stack, browser)
        passwords = accounts(stack, browser)
        phase = int(sys.argv[1])
        if phase == 5:
            alice = stack.members()["alice"]
            stack.manage("disable", id=alice["id"])
            stack.manage("delete", id=alice["id"], username="alice")
            assert "alice" not in stack.members()
            assert len(stack.jf.request("/Library/VirtualFolders", token=stack.key)) == 2
            assert all(u["Name"] != "alice" for u in stack.jf.request("/Users", token=stack.key))
            print("Passed: permanent member deletion")
        if phase >= 6:
            alice, bob, movie = download(stack, browser, passwords, phase)
            if phase == 6:
                stack.call("/api/requests/cancel", {"id": movie["id"], "file": movie["file"]}, alice)
                assert not stack.call("/api/requests", cookie=alice)
                assert len(stack.call("/api/requests", cookie=bob)) == 1
                print("Passed: independent ownership")
                admin_downloads(stack, browser, movie)
            if phase >= 7:
                copies = imports(stack, browser, passwords, alice, bob, movie)
                if phase >= 8:
                    cleanup(stack, browser, alice, bob, movie, *copies)
                if phase >= 9:
                    resources(stack, browser, bob)
        browser.close()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"5", "6", "7", "8", "9", "10", "tv"}:
        raise SystemExit("Choose a supported phase: make browser-test PHASE=tv or 5 through 10")
    isolated(exercise, media=sys.argv[1] != "5")
