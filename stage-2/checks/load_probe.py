"""Stage-2 L3/L4 latency probe: the stage-1 probe with packages spread over plain, wren,
heron and crane (25 each, versions written in each ecosystem's grammar, some up to 64
characters), so POST /plans slots=1000 shares slots across many deployments.

Fleet: 20 teams, 300 deployments (all windows), 100 packages x 30 releases = 3,000
releases, 600 advisories (6 per package, each covering versions below 1.20.0, severities
spread), every deployment running 30 packages at an old version -> up to 54,000 open
exposures. Then:
  - reset time (limit 10 s)
  - GET /exposures limit=500 paged to the end, GET /summary, each <= 1 s
  - POST /plans slots=1000 <= 1 s
  - 50 requests in flight at once (mixed GET /exposures limit=500, /summary,
    /deployments/{id}, POST scans, POST releases), repeated for several rounds; every one <= 1 s
  - export (reported only) and import time (limit 10 s)

  python load_probe.py --url http://127.0.0.1:PORT
Exit status 0 when every limit held.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import random
import sys
import time
import uuid

import httpx

FEED, SCANNER, OPS = "lp-feed", "lp-scan", "lp-ops"


def body():
    teams = [{"team_id": f"team{i:02d}", "token": f"lp-team-{i}"} for i in range(20)]
    deps = [{"deployment_id": f"dep{i:03d}", "team_id": f"team{i % 20:02d}",
             "criticality": 1 + i % 5, "windows": [0, 1, 2, 3, 4, 5, 6]} for i in range(300)]
    return {"teams": teams, "deployments": deps, "feed_token": FEED, "scanner_token": SCANNER,
            "ops_token": OPS}


class Probe:
    def __init__(self, url):
        self.c = httpx.Client(base_url=url, timeout=15,
                              limits=httpx.Limits(max_connections=60, max_keepalive_connections=60))
        self.worst = {}
        self.over = []

    def req(self, label, method, path, token=None, json=None, params=None, limit=1.0):
        h = {}
        if token:
            h["Authorization"] = f"Bearer {token}"
        if method == "POST" and not path.startswith("/_test"):
            h["Idempotency-Key"] = uuid.uuid4().hex
        t = time.monotonic()
        r = self.c.request(method, path, json=json, params=params, headers=h)
        dt = time.monotonic() - t
        self.worst[label] = max(self.worst.get(label, 0), dt)
        if dt > limit:
            self.over.append((label, round(dt, 3)))
        return r, dt


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--rounds", type=int, default=6)
    a = ap.parse_args()
    p = Probe(a.url.rstrip("/"))
    rng = random.Random(7)
    r, dt = p.req("reset", "POST", "/_test/reset", json=body(), limit=10)
    assert r.status_code == 204, r.text[:300]
    ECOS = ("plain", "wren", "heron", "crane")
    pk = [f"pkg{i:03d}" for i in range(100)]
    eco_of = {n: ECOS[i % 4] for i, n in enumerate(pk)}

    def ver(name, minor, patch=0):
        e = eco_of[name]
        if e == "plain":
            return f"1.{minor}.{patch}"
        if e == "wren":
            return f"1.{minor}.{patch}+build.{'x' * 40}" if minor % 7 == 3 else f"1.{minor}.{patch}"
        if e == "heron":
            return f"1.{minor}.{patch}" if minor % 2 else f"0!1.{minor}.{patch}.0"
        return f"1:1.{minor:03d}.{patch}-1"

    def ent(n, v):
        return {"ecosystem": eco_of[n], "package": n, "version": v}
    t0 = time.monotonic()
    for name in pk:
        for minor in range(30):
            r, _ = p.req("load:release", "POST", "/releases", FEED,
                         {"ecosystem": eco_of[name], "package": name,
                          "version": ver(name, minor), "day": 0})
            assert r.status_code == 201, r.text[:200]
    sev = [95, 80, 60, 30, 75, 50]
    for i, name in enumerate(pk):
        for j in range(6):
            r, _ = p.req("load:advisory", "POST", "/advisories", FEED, {
                "advisory_id": f"ADV-{i:03d}-{j}", "ecosystem": eco_of[name], "package": name,
                "ranges": [{"introduced": None, "fixed": ver(name, 20 - j)}],
                "severity": sev[j], "likelihood": 100, "day": 0})
            assert r.status_code == 201, r.text[:200]
    for d in range(300):
        names = rng.sample(pk, 30)
        r, _ = p.req("load:scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, {
            "day": 0, "packages": [ent(n, ver(n, rng.randrange(10))) for n in sorted(names)]})
        assert r.status_code == 200, r.text[:200]
    print(f"loaded in {time.monotonic() - t0:.1f}s")
    r, _ = p.req("summary", "GET", "/summary", OPS)
    print("summary", r.json())
    after, n = None, 0
    while True:
        r, _ = p.req("exposures:page500", "GET", "/exposures", OPS,
                     params={"limit": 500, **({"after": after} if after else {})})
        j = r.json()
        n += len(j["exposures"])
        if not j["has_more"]:
            break
        last = j["exposures"][-1]
        after = f"{last['deployment_id']}/{last['advisory_id']}"
    print("exposures listed", n)
    r, _ = p.req("plan:1000", "POST", "/plans", OPS, {"day": 1, "slots": 1000})
    assert r.status_code == 201, r.text[:200]
    print("plan upgrades", len(r.json()["plan"]["upgrades"]), "(slots=1000, shared)")
    r, _ = p.req("dashboard", "GET", "/dashboard")
    print("dashboard", r.status_code)

    def one(k, day):
        kind = k % 5
        if kind == 0:
            extra = {"ecosystem": ECOS[k % 4]} if k % 2 else {}
            return p.req("c:exposures500", "GET", "/exposures", OPS,
                         params={"limit": 500, "after": f"dep{rng.randrange(300):03d}/A",
                                 **extra})
        if kind == 1:
            return p.req("c:summary", "GET", "/summary", OPS)
        if kind == 2:
            return p.req("c:deployment", "GET", f"/deployments/dep{k % 300:03d}",
                         f"lp-team-{k % 20}")
        if kind == 3:
            d = rng.randrange(300)
            return p.req("c:scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, {
                "day": day, "packages": [ent(n, ver(n, rng.randrange(30)))
                                         for n in sorted(rng.sample(pk, 30))]})
        return p.req("c:release", "POST", "/releases", FEED,
                     {**(lambda n: {"ecosystem": eco_of[n], "package": n,
                                    "version": ver(n, 40 + day, k)})(rng.choice(pk)),
                      "day": day})
    for rnd in range(a.rounds):
        day = 2 + rnd
        with cf.ThreadPoolExecutor(50) as ex:
            rs = list(ex.map(lambda k: one(k, day), range(50)))
        bad = [x[0].status_code for x in rs if x[0].status_code >= 500]
        assert not bad, bad
        p.req("plan:1000", "POST", "/plans", OPS, {"day": day, "slots": 1000})
    r, dt = p.req("export", "GET", "/_test/export", limit=10)
    doc = r.json()
    print(f"export {len(r.content) / 1e6:.1f} MB")
    r, dt = p.req("import", "POST", "/_test/import", json=doc, limit=10)
    assert r.status_code == 204, r.text[:200]
    for k, v in sorted(p.worst.items()):
        print(f"worst {k:20s} {v:.3f}s")
    print("OVER LIMIT:", p.over[:20] if p.over else "none")
    return 1 if p.over else 0


if __name__ == "__main__":
    sys.exit(main())
