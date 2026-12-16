# tests/ui/test_site_view.py
# Purpose: The web page a run's step built, shown running in its Deliverables (harness.ui.site_view, page/
#   deliverables_panel.js dlSite). The server: a page's address gives its own files and nothing else of Haskap's, an
#   address of one of its views gives the page, no path leads out, an unknown name, the gateway and another device get
#   nothing, and its policy keeps it to itself. In a real Chrome: it runs small under what the step said, only while it is
#   in view, opens big as on a computer and a phone, its links and storage work, and it reaches neither the internet
#   nor Haskap's page. Desktop and phone width, light and dark, and right to left.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import http.client
import json

import pytest

from harness.host import sites
from harness.runtime import confine
from harness.ui import site_view
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_run_questions_ui import _running
from tests.ui.test_workspace_run_ui import _site_run, _tab

SHOTS = shots_folder("site-view")
SITE = {
    "index.html": ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                   '<link rel="stylesheet" href="/assets/site.css"><script type="module" crossorigin src="/assets/main.js"></script></head>'
                   '<body><header><b>Simple Watches</b><nav><a href="/">Home</a> <a href="/collection">Collection</a></nav></header><main id="app"></main></body></html>'),
    "assets/site.css": ("*{box-sizing:border-box}body{margin:0;font:17px/1.5 Georgia,serif;color:#1b2430;background:#f5f1e8}"
                        "header{display:flex;justify-content:space-between;padding:26px 6%}a{color:inherit;margin-left:20px}"
                        "main{display:flex;flex-wrap:wrap;gap:40px;align-items:center;padding:20px 6%}h1{font-size:60px;line-height:1.05;font-weight:400;max-width:480px}"
                        ".dial{width:min(440px,90%);aspect-ratio:1;border-radius:50%;background:radial-gradient(#2b4568,#0d1a2e);border:26px solid #cdb076}"),
    "assets/main.js": ("import {words} from './words.js'; const app = document.getElementById('app'), at = document.documentElement.dataset;"
                       "localStorage.setItem('seen', String(Number(localStorage.getItem('seen') || 0) + 1));"
                       "const show = () => { at.at = location.pathname; app.innerHTML = location.pathname === '/collection' ? '<h1>Five watches</h1>' : '<h1>' + words + '</h1><div class=dial></div>'; };"
                       "document.querySelector('nav').onclick = e => { if (e.target.href) { e.preventDefault(); history.pushState(null, '', e.target.getAttribute('href')); show(); } }; show();"
                       "fetch('https://example.com/').then(() => { at.net = 'open'; }, () => { at.net = 'blocked'; });"
                       "fetch('http://127.0.0.1:' + location.port + '/healthz').then(() => { at.haskap = 'open'; }, () => { at.haskap = 'blocked'; });"
                       "try { at.parent = parent.document.title; } catch (e) { at.parent = 'blocked'; } at.ran = '1';"),
    "assets/words.js": "export const words = 'Time, kept simple.';",
    "story.html": "<!doctype html><p>The story",
}


# Keeps SITE as what step ``node`` of run folder ``d`` built.
def _built(tmp_path, d, node: str) -> None:
    work = tmp_path / f"work-{node}" / "dist"
    for rel, text in SITE.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text)
    assert sites.keep(d, node, work.parent, "")


# GET ``path`` of the server on ``port`` as ``host``. Returns: (status, headers, text).
def _get(port: int, host: str, path: str, **headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("GET", path, headers={"Host": host, **headers})
    r = c.getresponse()
    out = r.status, dict(r.getheaders()), r.read().decode("utf-8", "replace")
    c.close()
    return out


def test_a_page_has_its_own_address_and_nothing_else(journey, tmp_path):
    d = tmp_path / "run"
    _built(tmp_path, d, "home")
    port = int(journey["base"].rsplit(":", 1)[1].strip("/"))
    status, got = site_view.open_site(d, "home", f"127.0.0.1:{port}")
    host = f"{got['token']}.localhost:{port}"
    assert status == 200 and got["url"] == f"http://{host}/" and not site_view.seen(got["token"])
    # The same page keeps its address; another device, a step with none and a wrong name get none.
    assert site_view.open_site(d, "home", f"localhost:{port}")[1]["token"] == got["token"]
    assert site_view.open_site(d, "home", "haskap.example.com")[0] == 409 and site_view.open_site(d, "home", "")[0] == 409
    assert site_view.open_site(d, "shop", f"127.0.0.1:{port}")[0] == 404
    assert site_view.open_site(d, "../home", f"127.0.0.1:{port}")[0] == 404
    status, headers, body = _get(port, host, "/")
    assert status == 200 and "Simple Watches" in body and site_view.seen(got["token"])
    policy = headers["Content-Security-Policy"]
    assert "default-src 'self' data: blob:;" in policy and "connect-src 'self' data: blob:;" in policy
    assert f"frame-ancestors http://127.0.0.1:{port} " in policy and "allow-popups" not in policy
    assert "camera=()" in headers["Permissions-Policy"] and "Set-Cookie" not in headers
    # Its views, a page of its own, and the site published under a folder.
    assert "Simple Watches" in _get(port, host, "/collection/one")[2] and "The story" in _get(port, host, "/story")[2]
    assert _get(port, host, "/shop/assets/words.js?v=2")[2] == SITE["assets/words.js"]
    # Nothing but its files: not Haskap's routes, its page or its records, by no way out.
    for path in ("/api/meta.json", "/healthz.txt", "/../site.json", "/%2e%2e/site.json", "/..%2fsite.json", "/assets/../../site.json", "/assets/gone.js"):
        status, _h, body = _get(port, host, path)
        assert status == 404 and "digest" not in body, (path, status, body[:80])
    assert "Simple Watches" in _get(port, host, "/api/meta")[2]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("POST", "/api/entry-runs", body="{}", headers={"Host": host, "Content-Type": "application/json"})
    assert c.getresponse().status == 403
    c.close()
    assert _get(port, host, "/", **{"X-Forwarded-For": "10.0.0.9"})[0] == 404
    assert _get(port, f"{'0' * 32}.localhost:{port}", "/")[0] == 404 and _get(port, f"x.localhost:{port}", "/")[0] == 403


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_the_page_runs_in_deliverables(journey, tmp_path):
    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d, _at = _site_run(state.host_runs_root, "host-20261121-100000-a1a1a1")
    _built(tmp_path, d, "home")
    driver = _running(d)
    page = _page(journey, tmp_path)
    # What the page at the address ending in ``.localhost`` holds, asked of its own frame.
    said = "return [document.documentElement.dataset.at, document.documentElement.dataset.net, document.documentElement.dataset.haskap, document.documentElement.dataset.parent]"
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=ws-open][data-state=running]'), 30000); return 1", timeout=60)
        page.click("[data-part=ws-open]")
        _tab(page, "deliverables")
        got = page.js("""const f = await until(() => document.querySelector('[data-part=run-site] iframe'), 20000), v = f.parentElement.getBoundingClientRect(), r = f.getBoundingClientRect();
            return {src: f.src, sandbox: f.getAttribute('sandbox'), fits: [Math.round(r.width - v.width), Math.round(r.height - v.height)], inert: f.parentElement.hasAttribute('inert'),
              order: [...document.querySelector('[data-node=home] .dl-body').children].map(x => x.dataset.part)}""")
        assert site_view.token_of(got["src"].split("/")[2]) and "allow-popups" not in got["sandbox"], got
        assert max(map(abs, got["fits"])) <= 1 and got["inert"] and got["order"][0] == "run-site", got
        page.js("await new Promise(r => setTimeout(r, 1500)); return 1")
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); await new Promise(r => setTimeout(r, 300)); return 1")
            for w, h in ((1280, 900), (390, 844)):
                page.size(w, h)
                page.js("await new Promise(r => setTimeout(r, 1200)); return 1")
                assert page.js("const b = document.querySelector('.cr-side-body'); return b.scrollWidth - b.clientWidth") <= 1
                if SHOTS.name:
                    page.screenshot(SHOTS / f"small-{theme}-{w}.png", w)
        page.size(1280, 900)
        # It stays as it is while the run is read again, and runs only while it is in view.
        page.js("document.querySelector('[data-part=run-site] iframe').mine = 1; wsRunShown().drawFiles(); return 1")
        assert page.js("return document.querySelector('[data-part=run-site] iframe').mine") == 1
        _tab(page, "changes")
        page.js("await until(() => !document.querySelector('[data-part=run-site] iframe'), 8000); return 1")
        _tab(page, "deliverables")
        page.js("await until(() => document.querySelector('[data-part=run-site] iframe'), 8000); return 1")
        # Big: as on a computer, then a phone.
        page.click("[data-part=run-site-open]")
        big = page.js("""const v = await until(() => document.querySelector('[data-part=run-site-big] iframe'), 15000); await new Promise(r => setTimeout(r, 1500));
            return {w: v.clientWidth, inert: !!v.closest('[inert]'), bar: document.querySelector('[data-part=run-site-bar]').innerText.replace(/\\s+/g, ' ').trim()}""")
        assert big == {"w": 1280, "inert": False, "bar": "Computer Phone Open in your browser"}, big
        if SHOTS.name:
            page.screenshot(SHOTS / "big.png", 1280)
        page.click("[data-part=run-site-bar] [data-width='390']")
        phone = page.js("await new Promise(r => setTimeout(r, 1200)); const f = document.querySelector('[data-part=run-site-big] iframe'); return [f.clientWidth, document.querySelector('[data-part=run-site-big]').clientHeight > 500]")
        assert phone == [390, True], phone
        if SHOTS.name:
            page.screenshot(SHOTS / "phone.png", 1280)
        page.js("document.querySelector('[data-part=pop-close]').click(); document.documentElement.dir = 'rtl'; return 1")
        page.js("await new Promise(r => setTimeout(r, 1500)); return 1")
        rtl = page.js("const f = document.querySelector('[data-part=run-site] iframe'), v = f.parentElement.getBoundingClientRect(), r = f.getBoundingClientRect(); return [Math.round(r.left - v.left), Math.round(r.right - v.right)]")
        assert max(map(abs, rtl)) <= 1, rtl
        assert not page.errors, page.errors
        # As a page of its own, where it can be asked: it runs, keeps to itself, its links and storage work.
        page.js(f"location.href = {json.dumps(got['src'])}; return 1")
        page.js("await until(() => document.documentElement.dataset.ran && document.documentElement.dataset.net && document.documentElement.dataset.haskap, 15000); return 1")
        assert page.js(said)[:3] == ["/", "blocked", "blocked"]
        page.js("document.querySelector('nav a[href=\"/collection\"]').click(); location.reload(); return 1")
        page.js("await until(() => document.documentElement.dataset.at === '/collection', 15000); return 1")
        assert page.js("return [document.querySelector('h1').innerText, Number(localStorage.getItem('seen')) > 1, document.cookie]") == ["Five watches", True, ""]
    finally:
        page.close()
        if driver.poll() is None:
            driver.kill()
            driver.wait()
