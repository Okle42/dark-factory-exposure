"""Stage-3 latency probe at the data-volume limit (stage-1 §2: 20 teams, 300 deployments,
100 packages, 3,000 releases, 600 advisories, 30 packages per deployment, 180 days; every
request <= 1 s, reset/import <= 10 s, 50 in flight).

--part sets   the set search: 100 wren packages in lockstep clusters of K (every release
              1.k.0 of a member requires each other member of its cluster in
              [1.k.0, 1.(k+1).0)), 30 releases each, so closing any exposure takes a set
              moving the whole cluster together (K upgrades) and every smaller set is broken.
              300 deployments run 30 packages each; 600 advisories. POST /plans is timed
              with slots=1000, with slots=K (just enough), with slots=K-1 (no set fits)
              and with slots=1, for each K given.
--part past   as_of after 180 days: the same fleet size with requirements chains, then for
              each of 180 days releases, advisories, rescans, changes, an exploited flag and
              a plan; then GET /exposures (paged to the end), /summary and
              /deployments/{id} as_of days 0..179 (sampled), 50 as_of reads in flight, and
              export/import.

  python load_probe.py --url http://127.0.0.1:PORT --part sets --k 2 4 6 8 10
  python load_probe.py --url http://127.0.0.1:PORT --part past
Exit status 0 when every limit held.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import random
import sys
import time
import uuid

import httpx

FEED, SCANNER, OPS = "lp-feed", "lp-scan", "lp-ops"
ALLWEEK = [0, 1, 2, 3, 4, 5, 6]


def fleet():
    teams = [{"team_id": f"team{i:02d}", "token": f"lp-team-{i}"} for i in range(20)]
    deps = [{"deployment_id": f"dep{i:03d}", "team_id": f"team{i % 20:02d}",
             "criticality": 1 + i % 5, "windows": ALLWEEK} for i in range(300)]
    return {"teams": teams, "deployments": deps, "feed_token": FEED, "scanner_token": SCANNER,
            "ops_token": OPS}


class Probe:
    def __init__(self, url):
        self.c = httpx.Client(base_url=url, timeout=30, limits=httpx.Limits(
            max_connections=60, max_keepalive_connections=60))
        self.worst: dict = {}
        self.over: list = []

    def req(self, label, method, path, token=None, json=None, params=None, limit=1.0):
        h = {"Authorization": f"Bearer {token}"} if token else {}
        if method == "POST" and not path.startswith("/_test"):
            h["Idempotency-Key"] = uuid.uuid4().hex
        t = time.monotonic()
        r = self.c.request(method, path, json=json, params=params, headers=h)
        dt = time.monotonic() - t
        self.worst[label] = max(self.worst.get(label, 0), dt)
        if dt > limit:
            self.over.append((label, round(dt, 3)))
        return r, dt

    def must(self, r, *codes):
        if r.status_code not in codes:
            raise SystemExit(f"unexpected {r.status_code} {r.text[:300]}")
        return r


def name(i):
    return f"pk{i:02d}"


def v(k):
    return f"1.{k}.0"


def sets_part(p: Probe, k: int) -> None:
    p.must(p.req("reset", "POST", "/_test/reset", json=fleet(), limit=10)[0], 204)
    clusters = [list(range(c, min(c + k, 100))) for c in range(0, 100, k)]
    for members in clusters:
        for i in members:
            for r in range(30):
                req = [{"package": name(j), "range": {"introduced": v(r), "fixed": v(r + 1)}}
                       for j in members if j != i][:10]
                p.must(p.req("release", "POST", "/releases", FEED, json={
                    "ecosystem": "wren", "package": name(i), "version": v(r), "day": 0,
                    "requires": req})[0], 201)
    for i in range(100):
        for a in range(6):
            p.must(p.req("advisory", "POST", "/advisories", FEED, json={
                "advisory_id": f"A{i:02d}-{a}", "ecosystem": "wren", "package": name(i),
                "ranges": [{"introduced": None, "fixed": v(3 + 4 * a)}],
                "severity": 10 + (i * 7 + a * 13) % 90, "likelihood": 0, "day": 0})[0], 201)
    for d in range(300):
        start = (d * 3) % len(clusters)
        pkgs, c = [], start
        while len(pkgs) + len(clusters[c % len(clusters)]) <= 30:
            pkgs += clusters[c % len(clusters)]
            c += 1
        base = d % 3
        p.must(p.req("scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, json={
            "day": 0, "packages": [{"ecosystem": "wren", "package": name(i), "version": v(base)}
                                   for i in pkgs]})[0], 200)
    s = p.must(p.req("summary", "GET", "/summary", OPS)[0], 200).json()
    print(f"K={k}: open exposures {s['open_exposures']}")
    for day, slots in enumerate((1000, k, k - 1, 1)):   # one plan per day
        if slots < 1:
            continue
        r, dt = p.req(f"plan K={k} slots={slots}", "POST", "/plans", OPS,
                      json={"day": day, "slots": slots})
        p.must(r, 201)
        up = r.json()["plan"]["upgrades"]
        print(f"  K={k} slots={slots}: {dt:.3f}s, {len(up)} upgrades")


def past_part(p: Probe) -> None:
    rnd = random.Random(180)
    t0 = time.monotonic()
    p.must(p.req("reset", "POST", "/_test/reset", json=fleet(), limit=10)[0], 204)
    eco = "wren"
    latest = {i: 0 for i in range(100)}          # newest release index per package
    released = 0

    def release(i, day):
        nonlocal released
        r = latest[i] + 1 if released >= 100 else 0
        latest[i] = r
        req = [{"package": name(j), "range": {"introduced": "1.0.0", "fixed": None}}
               for j in (i + 1, i + 2) if j < 100]
        p.must(p.req("release", "POST", "/releases", FEED, json={
            "ecosystem": eco, "package": name(i), "version": v(r), "day": day,
            "requires": req})[0], 201)
        released += 1

    for i in range(100):
        release(i, 0)
    running = {d: {i: 0 for i in rnd.sample(range(100), 30)} for d in range(300)}
    for d in range(300):
        p.must(p.req("scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, json={
            "day": 0, "packages": [{"ecosystem": eco, "package": name(i), "version": v(r)}
                                   for i, r in running[d].items()]})[0], 200)
    advisories = 0
    for day in range(180):
        for _ in range(16 if day < 179 else 0):
            if released < 3000:
                release(rnd.randrange(100), day)
        for _ in range(4 if advisories < 600 else 0):
            i = rnd.randrange(100)
            p.must(p.req("advisory", "POST", "/advisories", FEED, json={
                "advisory_id": f"A{advisories:03d}", "ecosystem": eco, "package": name(i),
                "ranges": [{"introduced": None, "fixed": v(latest[i] + 1)}],
                "severity": rnd.randrange(1, 100), "likelihood": 0, "day": day})[0], 201)
            if advisories % 9 == 0:
                p.must(p.req("exploited", "POST", f"/advisories/A{advisories:03d}/exploited",
                             FEED, json={"day": day})[0], 200)
            advisories += 1
        for d in rnd.sample(range(300), 25):
            for i in rnd.sample(list(running[d]), 3):
                running[d][i] = rnd.randint(running[d][i], latest[i])
            p.must(p.req("scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, json={
                "day": day, "packages": [{"ecosystem": eco, "package": name(i),
                                          "version": v(r)} for i, r in running[d].items()]})[0],
                   200)
        for d in rnd.sample(range(300), 2):
            p.must(p.req("change", "POST", f"/deployments/dep{d:03d}/changes", OPS, json={
                "day": day, "criticality": rnd.randint(1, 5),
                "windows": sorted(rnd.sample(ALLWEEK, 3))})[0], 200)
        p.must(p.req("plan", "POST", "/plans", OPS, json={"day": day, "slots": 50})[0], 201)
    s = p.must(p.req("summary", "GET", "/summary", OPS)[0], 200).json()
    print(f"built 180 days in {time.monotonic() - t0:.0f}s: {released} releases, "
          f"{advisories} advisories, open now {s['open_exposures']}")
    largest = 0
    for day in (0, 30, 60, 90, 120, 150, 178, 179):
        n, after = 0, None
        while True:
            params = {"limit": 500, "as_of": day, **({"after": after} if after else {})}
            r = p.must(p.req("exposures as_of", "GET", "/exposures", OPS, params=params)[0],
                       200).json()
            n += len(r["exposures"])
            if not r["has_more"]:
                break
            last = r["exposures"][-1]
            after = f"{last['deployment_id']}/{last['advisory_id']}"
        largest = max(largest, n)
        p.must(p.req("summary as_of", "GET", "/summary", OPS, params={"as_of": day})[0], 200)
        p.must(p.req("deployment as_of", "GET", "/deployments/dep007", OPS,
                     params={"as_of": day})[0], 200)
    print(f"largest past listing {largest} exposures")

    def one(_):
        day = rnd.randrange(180)
        kind = rnd.randrange(3)
        if kind == 0:
            return p.req("in flight exposures as_of", "GET", "/exposures", OPS,
                         params={"limit": 500, "as_of": day})[0].status_code
        if kind == 1:
            return p.req("in flight summary as_of", "GET", "/summary", OPS,
                         params={"as_of": day})[0].status_code
        return p.req("in flight deployment as_of", "GET",
                     f"/deployments/dep{rnd.randrange(300):03d}", OPS,
                     params={"as_of": day})[0].status_code

    for _ in range(3):
        with cf.ThreadPoolExecutor(50) as pool:
            codes = list(pool.map(one, range(50)))
        if set(codes) != {200}:
            raise SystemExit(f"in-flight as_of reads answered {sorted(set(codes))}")
    r, dt = p.req("export", "GET", "/_test/export", limit=10)
    doc = p.must(r, 200).content
    print(f"export {len(doc) / 1e6:.1f} MB in {dt:.3f}s")
    parsed = r.json()
    if isinstance(parsed, dict):
        sizes = sorted(((len(json.dumps(val)), key) for key, val in parsed.items()), reverse=True)
        print("largest parts of the export:", [(k, f"{n / 1e6:.1f} MB") for n, k in sizes[:4]])
    t = time.monotonic()
    r = p.c.post("/_test/import", content=doc, headers={"Content-Type": "application/json"})
    dt = time.monotonic() - t
    p.worst["import"] = dt
    if dt > 10:
        p.over.append(("import", round(dt, 3)))
    if r.status_code != 204:
        p.over.append(("import of its own export", r.status_code, r.text[:120]))
        return
    p.must(p.req("summary as_of after import", "GET", "/summary", OPS,
                 params={"as_of": 90})[0], 200)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--part", choices=("sets", "past"), required=True)
    ap.add_argument("--k", type=int, nargs="*", default=[2, 4, 6, 8, 10])
    a = ap.parse_args()
    p = Probe(a.url)
    if a.part == "sets":
        for k in a.k:
            sets_part(p, k)
    else:
        past_part(p)
    for label, worst in sorted(p.worst.items()):
        print(f"worst {label}: {worst:.3f}s")
    print("OVER LIMIT:", p.over[:20] if p.over else "none")
    return 1 if p.over else 0


if __name__ == "__main__":
    sys.exit(main())
