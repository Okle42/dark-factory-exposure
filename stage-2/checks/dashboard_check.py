"""Dashboard check (stage-2.md "Dashboard") in real Chromium, at 375 px and 1440 px.

Resets a fleet with exposures in all four ecosystems (more than 50 in plain, one exploited,
one overdue), then at each width checks every state the section names: before open, error
(feed token, team token, unknown token), loaded (summary = GET /summary; rows = first 50 of
GET /exposures in order; package "eco name"; version as written; due = fix_by; state
exploited > overdue > open), each filter value incl. one with no rows, refresh keeping token
and filter (and picking up new data). Also: no request leaves the service's host, no
horizontal page scroll, no testid'd value element is empty or zero-sized. Screenshots of
every state go to --shots for a person to look at.

  python dashboard_check.py --url http://127.0.0.1:PORT --shots ./shots
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import uuid
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import sync_playwright

FEED, SCANNER, OPS, T1 = "dfeed", "dscan", "dops", "dteam1"
ECOS = ("plain", "wren", "heron", "crane")


def tid(name):
    return f"[data-testid='{name}']"


class Api:
    def __init__(self, url):
        self.c = httpx.Client(base_url=url, timeout=10)

    def post(self, path, body, token):
        r = self.c.post(path, json=body, headers={"Authorization": f"Bearer {token}",
                                                   "Idempotency-Key": uuid.uuid4().hex})
        assert r.status_code in (200, 201), (path, body, r.status_code, r.text[:200])
        return r.json()

    def get(self, path, **params):
        r = self.c.get(path, params=params, headers={"Authorization": f"Bearer {OPS}"})
        assert r.status_code == 200, r.text[:200]
        return r.json()


def seed(api: Api, empty_eco: str | None = "crane"):
    deps = [{"deployment_id": f"dep{i:02d}", "team_id": "t1", "criticality": 1 + i % 5,
             "windows": [1]} for i in range(30)]
    r = api.c.post("/_test/reset", json={"teams": [{"team_id": "t1", "token": T1}],
                                         "deployments": deps, "feed_token": FEED,
                                         "scanner_token": SCANNER, "ops_token": OPS})
    assert r.status_code == 204
    vers = {"plain": "1.0.0", "wren": "1.0.0-rc.1+b7", "heron": "1.0.0rc1", "crane": "1:1.0~rc1-1"}
    for eco in ECOS:
        api.post("/releases", {"ecosystem": eco, "package": "libz", "version": vers[eco],
                               "day": 0}, FEED)
    api.post("/releases", {"package": "libq", "version": "1.0.0", "day": 0}, FEED)
    for i in range(3):     # 3 plain advisories x 30 deployments = 90 plain exposures
        api.post("/advisories", {"advisory_id": f"P{i}", "package": "libz", "ranges": [
            {"introduced": None, "fixed": None}], "severity": 95 if i == 0 else 30,
            "likelihood": 0, "day": 0}, FEED)
    for eco in ECOS[1:]:
        if eco == empty_eco:
            continue
        api.post("/advisories", {"advisory_id": f"E-{eco}", "ecosystem": eco, "package": "libz",
                                 "ranges": [{"introduced": None, "fixed": None}],
                                 "severity": 60, "likelihood": 0, "day": 0}, FEED)
    for d in deps:
        api.post(f"/deployments/{d['deployment_id']}/scans", {"day": 0, "packages": [
            {"ecosystem": eco, "package": "libz", "version": vers[eco]} for eco in ECOS]},
            SCANNER)
    api.post("/advisories/P1/exploited", {"day": 8}, FEED)   # P0 (sev 95, +7) overdue at 8


def visible(page, name):
    loc = page.locator(tid(name))
    return loc.count() > 0 and loc.first.is_visible()


def check_width(browser, url, width, shots, api, fails):
    host = urlsplit(url).netloc
    ctx = browser.new_context(base_url=url, viewport={"width": width, "height": 900})
    page = ctx.new_page()
    foreign = []
    page.on("request", lambda req: foreign.append(req.url)
            if urlsplit(req.url).netloc not in (host, "") and not req.url.startswith("data:")
            else None)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def fail(msg):
        fails.append(f"[{width}px] {msg}")

    def shot(name):
        page.screenshot(path=str(shots / f"{width}-{name}.png"), full_page=True)

    def no_hscroll(state):
        sw = page.evaluate("document.documentElement.scrollWidth")
        if sw > width + 1:
            fail(f"{state}: page scrolls sideways (scrollWidth {sw} > {width})")

    def nothing_of_fleet(state):
        for n in ("summary-day", "summary-open-exposures", "summary-overdue",
                  "summary-exploited-open", "summary-risk"):
            if visible(page, n):
                fail(f"{state}: {n} visible")
        if page.locator("[data-testid^='exposure-']:visible").count():
            fail(f"{state}: exposure rows visible")

    r = page.goto("/dashboard")
    if r is None or r.status != 200:
        fail(f"GET /dashboard answered {r and r.status}")
        ctx.close()
        return
    for n in ("dashboard-token", "dashboard-open", "dashboard-refresh", "exposures-ecosystem"):
        if page.locator(tid(n)).count() == 0:
            fail(f"missing {n}")
    nothing_of_fleet("before open")
    if visible(page, "dashboard-error"):
        fail("before open: error visible")
    no_hscroll("before open")
    shot("1-before-open")

    for bad, label in ((FEED, "feed"), (T1, "team"), ("nope", "unknown")):
        page.goto("/dashboard")            # fresh page: no error left over from the last try
        page.fill(tid("dashboard-token"), bad)
        page.click(tid("dashboard-open"))
        try:
            page.locator(tid("dashboard-error")).wait_for(state="visible", timeout=5000)
            if not page.locator(tid("dashboard-error")).inner_text().strip():
                fail(f"error ({label} token): no message")
        except Exception:  # noqa: BLE001
            fail(f"error ({label} token): dashboard-error not visible")
        page.wait_for_timeout(1500)        # let every read of this attempt settle
        if not visible(page, "dashboard-error"):
            fail(f"error ({label} token): error gone after reads settled")
        nothing_of_fleet(f"error ({label} token)")
        no_hscroll(f"error {label}")
        shot(f"2-error-{label}")

    # error then success on one page: the error must go away and the fleet appear
    page.fill(tid("dashboard-token"), OPS)
    page.click(tid("dashboard-open"))
    page.locator(tid("summary-day")).wait_for(state="visible", timeout=5000)
    if visible(page, "dashboard-error"):
        fail("loaded: error still visible")

    def check_loaded(state, eco):
        summary = api.get("/summary")
        for f in ("day", "open_exposures", "overdue", "exploited_open", "risk"):
            n = "summary-" + f.replace("_", "-")
            shown = page.locator(tid(n)).inner_text().strip()
            if shown != str(summary[f]):
                fail(f"{state}: {n} shows {shown!r}, GET /summary says {summary[f]}")
        want = api.get("/exposures", limit=50, **({"ecosystem": eco} if eco else {}))[
            "exposures"]
        rows = page.locator(f"{tid('exposures')} > *")
        ids = [rows.nth(i).get_attribute("data-testid") for i in range(rows.count())]
        exp_ids = [f"exposure-{e['deployment_id']}/{e['advisory_id']}" for e in want]
        if ids != exp_ids:
            fail(f"{state}: rows {len(ids)} {ids[:3]} != first 50 of GET /exposures "
                 f"{len(exp_ids)} {exp_ids[:3]}")
        for e in want[:50]:
            row = f"exposure-{e['deployment_id']}/{e['advisory_id']}"
            state_word = "exploited" if e["exploited"] else "overdue" if e["overdue"] else "open"
            for suffix, value in (("package", f"{e['ecosystem']} {e['package']}"),
                                  ("version", e["version"]), ("due", str(e["fix_by"])),
                                  ("state", state_word)):
                loc = page.locator(tid(f"{row}-{suffix}"))
                got = loc.inner_text().strip() if loc.count() else None
                if got != value:
                    fail(f"{state}: {row}-{suffix} shows {got!r}, want {value!r}")
                    return
                box = loc.bounding_box()
                if not box or box["width"] < 1 or box["x"] + box["width"] > width + 1:
                    fail(f"{state}: {row}-{suffix} zero-sized or cut off at the right edge")
                    return
        return len(want)

    n = check_loaded("loaded, all ecosystems", "")
    no_hscroll("loaded")
    shot("3-loaded-all")
    sel = page.locator(tid("exposures-ecosystem"))
    values = sel.locator("option").evaluate_all("os => os.map(o => o.value)")
    if sorted(values) != sorted(["", *ECOS]):
        fail(f"select option values {values}")
    for eco in ECOS:
        sel.select_option(eco)
        page.wait_for_timeout(600)
        n = check_loaded(f"filter {eco}", eco)
        no_hscroll(f"filter {eco}")
        shot(f"4-filter-{eco}{'-empty' if n == 0 else ''}")
    # refresh keeps token and filter and shows new data
    sel.select_option("wren")
    page.wait_for_timeout(600)
    api.post("/releases", {"ecosystem": "wren", "package": "libn", "version": "2.0.0",
                           "day": 9}, FEED)
    api.post("/advisories", {"advisory_id": "E-new", "ecosystem": "wren", "package": "libz",
                             "ranges": [{"introduced": None, "fixed": None}],
                             "severity": 99, "likelihood": 0, "day": 9}, FEED)
    page.click(tid("dashboard-refresh"))
    page.wait_for_timeout(800)
    if page.locator(tid("dashboard-token")).input_value() != OPS:
        fail("refresh: token not kept")
    if sel.input_value() != "wren":
        fail("refresh: filter not kept")
    check_loaded("after refresh (wren)", "wren")
    shot("5-after-refresh")
    transient_checks(ctx, page, fail)
    if foreign:
        fail(f"requests to other hosts: {foreign[:5]}")
    if errors:
        fail(f"page errors: {errors[:3]}")
    ctx.close()


RECORD = """(token) => {
  const vis = (el) => { if (!el) return false; const r = el.getBoundingClientRect();
    const st = getComputedStyle(el); return r.width > 0 && r.height > 0 &&
    st.visibility !== 'hidden' && st.display !== 'none'; };
  const input = document.querySelector("[data-testid='dashboard-token']");
  input.value = token; input.dispatchEvent(new Event('input', {bubbles: true}));
  window.__log = [];
  const sample = () => window.__log.push([
    vis(document.querySelector("[data-testid='dashboard-error']")),
    Array.from(document.querySelectorAll("[data-testid^='summary-'],[data-testid^='exposure-']"))
      .some(vis)]);
  document.querySelector("[data-testid='dashboard-open']").click();
  sample();                                   // right after the click, same task
  clearInterval(window.__timer);
  window.__timer = setInterval(sample, 5);
}"""


def transient_checks(ctx, page, fail):
    """WI-6a: with 600 ms of added network latency, record every 5 ms from the click on
    whether dashboard-error and any summary/exposure element are visible."""
    cdp = ctx.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 600,
                                                  "downloadThroughput": -1,
                                                  "uploadThroughput": -1})
    try:
        page.goto("/dashboard")
        page.fill(tid("dashboard-token"), "not-a-token")
        page.click(tid("dashboard-open"))
        page.locator(tid("dashboard-error")).wait_for(state="visible", timeout=10000)
        page.evaluate(RECORD, OPS)              # error showing, now open with the ops token
        page.locator(tid("summary-day")).wait_for(state="visible", timeout=10000)
        page.wait_for_timeout(300)
        log = page.evaluate("window.__log")
        if any(err for err, _ in log):
            fail(f"error -> ops Open: dashboard-error visible in "
                 f"{sum(e for e, _ in log)} of {len(log)} samples during the load")
        page.evaluate(RECORD, FEED)             # loaded, now open with a bad token
        page.locator(tid("dashboard-error")).wait_for(state="visible", timeout=10000)
        page.wait_for_timeout(300)
        log = page.evaluate("window.__log")
        if any(err and fleet for err, fleet in log):
            fail("loaded -> bad-token Open: fleet data visible together with the error")
        page.evaluate("clearInterval(window.__timer)")
    finally:
        cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0,
                                                      "downloadThroughput": -1,
                                                      "uploadThroughput": -1})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--shots", default="shots")
    a = ap.parse_args()
    url = a.url.rstrip("/")
    shots = pathlib.Path(a.shots)
    shots.mkdir(parents=True, exist_ok=True)
    api = Api(url)
    fails = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chromium", args=[
            f"--unsafely-treat-insecure-origin-as-secure={url}"])
        for width in (375, 1440):
            seed(api)
            check_width(browser, url, width, shots, api, fails)
        browser.close()
    print("screenshots in", shots.resolve())
    print("FAILS:", "\n  ".join(fails) if fails else "none")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
