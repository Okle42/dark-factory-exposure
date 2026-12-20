"""Stage-4 latency probe at the data-volume limit (stage-1 §2: 20 teams, 300 deployments,
100 packages, 3,000 releases, 600 advisories, 30 packages per deployment, 180 days; every
request <= 1 s, reset/import <= 10 s, 50 in flight).

--part sets   the set search: 100 wren packages in lockstep clusters of K (every release
              1.k.0 of a member requires each other member of its cluster in
              [1.k.0, 1.(k+1).0)), 30 releases each, so closing any exposure takes a set
              moving the whole cluster together (K upgrades) and every smaller set is broken.
              300 deployments run 30 packages each; 600 advisories. POST /plans is timed
              with slots=1000, with slots=K (just enough), with slots=K-1 (no set fits)
              and with slots=1, for each K given.
--part past   180 days at the data-volume limit with stage 4's traffic: releases with
              requires, advisories, exploit flags (some found late, with `since`), 3
              amendments a day, a withdrawal every 9 days, acceptances of open exposures,
              rescans, 6 late scans a day dated 1-14 days back, changes and a plan each day;
              then GET /exposures (paged) and /summary as_of and as_of+known, /deployments
              as_of, 50 reads in flight (as_of and as_of+known), export and re-import of that
              export with current, as_of and as_of+known reads and 402 replays identical,
              peak memory (--container).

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
        self.log: list = []            # (path, token, body, key, status, text) of POSTs

    def keyed(self, path, token, body, key):
        r = self.c.post(path, json=body, headers={"Authorization": f"Bearer {token}",
                                                  "Idempotency-Key": key})
        return r.status_code, r.text

    def req(self, label, method, path, token=None, json=None, params=None, limit=1.0):
        h = {"Authorization": f"Bearer {token}"} if token else {}
        if method == "POST" and not path.startswith("/_test"):
            h["Idempotency-Key"] = uuid.uuid4().hex
        t = time.monotonic()
        r = self.c.request(method, path, json=json, params=params, headers=h)
        dt = time.monotonic() - t
        if "Idempotency-Key" in h:
            self.log.append((path, token, json, h["Idempotency-Key"], r.status_code, r.text))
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


def sets_part(p: Probe, k: int, chain: bool = False) -> None:
    """Lockstep clusters of k; with `chain`, package i at 1.r.0 requires packages i+1..i+10
    at 1.r.x and each deployment runs 30 consecutive packages, so the block's tail requires
    packages the deployment does not run (deep chains, many dead branches)."""
    p.must(p.req("reset", "POST", "/_test/reset", json=fleet(), limit=10)[0], 204)
    clusters = [list(range(c, min(c + k, 100))) for c in range(0, 100, k)]
    if chain:
        clusters = [list(range(100))]
    for members in clusters:
        for i in members:
            for r in range(30):
                others = range(i + 1, min(i + 11, 100)) if chain else \
                    [j for j in members if j != i]
                req = [{"package": name(j), "range": {"introduced": v(r), "fixed": v(r + 1)}}
                       for j in others][:10]
                p.must(p.req("release", "POST", "/releases", FEED, json={
                    "ecosystem": "wren", "package": name(i), "version": v(r), "day": 0,
                    "requires": req})[0], 201)
    for i in range(100):
        for a in range(6):
            p.must(p.req("advisory", "POST", "/advisories", FEED, json={
                "advisory_id": f"A{i:02d}-{a}", "ecosystem": "wren", "package": name(i),
                "ranges": [{"introduced": None, "fixed": v(3 + 4 * a)}],
                "severity": 10 + (i * 7 + a * 13) % 90, "likelihood": 0, "day": 0})[0], 201)
    runs_of = {}
    for d in range(300):
        start = (d * 3) % len(clusters)
        pkgs, c = [], start
        runs_of[d] = []
        while not chain and len(pkgs) + len(clusters[c % len(clusters)]) <= 30:
            pkgs += clusters[c % len(clusters)]
            runs_of[d].append(clusters[c % len(clusters)])
            c += 1
        if chain:
            pkgs = list(range((d * 7) % 71, (d * 7) % 71 + 30))
        base = d % 3
        p.must(p.req("scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, json={
            "day": 0, "packages": [{"ecosystem": "wren", "package": name(i), "version": v(base)}
                                   for i in pkgs]})[0], 200)
    s = p.must(p.req("summary", "GET", "/summary", OPS)[0], 200).json()
    tag = "chain" if chain else f"K={k}"
    print(f"{tag}: open exposures {s['open_exposures']}")
    got = {}
    for day, slots in enumerate((1000, k, k - 1, 1)):   # one plan per day
        if slots < 1:
            continue
        r, dt = p.req(f"plan {tag} slots={slots}", "POST", "/plans", OPS,
                      json={"day": day, "slots": slots})
        p.must(r, 201)
        up = r.json()["plan"]["upgrades"]
        got[slots] = up
        print(f"  {tag} slots={slots}: {dt:.3f}s, {len(up)} upgrades")
        if chain and slots == 1000:
            # deployments whose block is pk70..pk99 can move the whole block to 1.29.0 in
            # one 30-upgrade set (pk99 requires nothing), closing every exposure they have;
            # rule 4 then requires each of them to be in a plan that has slots to spare
            whole = [f"dep{d:03d}" for d in range(300) if (d * 7) % 71 == 70]
            planned = {u["deployment_id"] for u in up}
            left = [d for d in whole if d not in planned]
            print(f"  chain rule 4: {len(whole)} deployments can close all exposures with a "
                  f"30-upgrade set; {len(left)} left with no upgrade: {left[:5]}")
            if left:
                p.over.append(("chain rule 4: sets left out with slots to spare", left[:5]))
    if not chain and 1000 in got:
        # every running package has open exposures (base <= 1.2.0, all advisories fixed at
        # 1.3.0 or later). A cluster a deployment runs and the plan leaves wholly unmoved can
        # move together to 1.29.0: a K-upgrade set rule 3 allows, closing its exposures. With
        # its K slots spare, rule 4 forbids leaving it (a partly moved cluster is impossible).
        up = got[1000]
        used = len({(u["package"], u["version"]) for u in up})
        moved = {(u["deployment_id"], u["package"]) for u in up}
        left = []
        for d in range(300):
            for members in runs_of[d]:
                if not any((f"dep{d:03d}", name(i)) in moved for i in members) and \
                        used + len(members) <= 1000:
                    left.append((f"dep{d:03d}", name(members[0])))
        print(f"  {tag} rule 4 (every cluster): {len(left)} unmoved clusters with a closing "
              f"set and spare slots; e.g. {left[:3]}")
        if left:
            p.over.append((f"{tag} rule 4: unmoved clusters", left[:5]))
    if not chain and k in got:
        # a cluster's K-set that the slots=K plan holds is a set rule 3 allows on its own
        # (lockstep, K slots); a deployment it holds that the slots=1000 plan leaves without
        # any upgrade breaks rule 4 there (that plan uses far fewer than 1000 - K slots)
        big = {u["deployment_id"] for u in got[1000]}
        used = len({(u["package"], u["version"]) for u in got[1000]})
        missing = sorted({u["deployment_id"] for u in got[k]} - big)
        if missing and used + k <= 1000:
            d = missing[0]
            example = sorted((u["package"], u["version"]) for u in got[k]
                             if u["deployment_id"] == d)
            print(f"  {tag} rule 4: slots=1000 plan uses {used} slots and leaves "
                  f"{len(missing)} deployments the slots={k} plan closes; e.g. {d}: {example}")
            p.over.append((f"{tag} rule 4: sets left out with slots to spare", missing[:5]))
    rnd = random.Random(k)

    def one(i, day):
        if i == 0:
            return p.req(f"in flight plan {tag}", "POST", "/plans", OPS,
                         json={"day": day, "slots": 1000})[0].status_code
        if i % 3 == 0:
            return p.req("in flight summary", "GET", "/summary", OPS)[0].status_code
        if i % 3 == 1:
            return p.req("in flight exposures", "GET", "/exposures", OPS, params={
                "limit": 500, "deployment_id": f"dep{rnd.randrange(300):03d}"})[0].status_code
        return p.req("in flight deployment", "GET", f"/deployments/dep{rnd.randrange(300):03d}",
                     OPS)[0].status_code

    for day in (4, 5, 6):                              # 50 in flight, one of them the plan
        with cf.ThreadPoolExecutor(50) as pool:
            codes = list(pool.map(lambda i: one(i, day), range(50)))
        if codes[0] != 201 or set(codes[1:]) != {200}:
            raise SystemExit(f"in flight answered {codes[:3]} {sorted(set(codes))}")


def pages(p, **params):
    out, after = [], None
    while True:
        r = p.must(p.req("exposures (snapshot)", "GET", "/exposures", OPS, params={
            "limit": 500, **params, **({"after": after} if after else {})})[0], 200).json()
        out += r["exposures"]
        if not r["has_more"]:
            return out
        last = r["exposures"][-1]
        after = f"{last['deployment_id']}/{last['advisory_id']}"


def snapshot(p, D) -> dict:
    """Reads compared before export and after re-import: current and as_of."""
    snap = {"exposures": pages(p), "summary": p.c.get("/summary", headers={
        "Authorization": f"Bearer {OPS}"}).text}
    for day in sorted({0, D // 4, D // 2, 3 * D // 4, D - 1}):
        snap[f"exposures@{day}"] = pages(p, as_of=day)
    for day in range(D):
        snap[f"summary@{day}"] = p.c.get("/summary", params={"as_of": day}, headers={
            "Authorization": f"Bearer {OPS}"}).text
    for day in sorted({0, D // 2, D - 20}):
        for known in sorted({day, day + 5, day + 14, D - 1}):
            snap[f"exposures@{day}/{known}"] = pages(p, as_of=day, known=known)
            snap[f"summary@{day}/{known}"] = p.c.get("/summary", params={
                "as_of": day, "known": known}, headers={"Authorization": f"Bearer {OPS}"}).text
    for d in range(0, 300, 15):
        for day in (None, 0, D // 2, D - 1):
            snap[f"dep{d}@{day}"] = p.c.get(f"/deployments/dep{d:03d}", params={} if day is None
                                            else {"as_of": day},
                                            headers={"Authorization": f"Bearer {OPS}"}).text
    return snap


class Memory:
    """Peak container memory from `docker stats`, polled in the background."""
    def __init__(self, container):
        import threading
        self.container, self.peak, self.stop = container, 0.0, False
        self.t = threading.Thread(target=self.run, daemon=True)
        if container:
            self.t.start()

    def run(self):
        import subprocess
        units = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}
        while not self.stop:
            out = subprocess.run(["docker", "stats", "--no-stream", "--format",
                                  "{{.MemUsage}}", self.container], capture_output=True,
                                 text=True).stdout.split("/")[0].strip()
            for u, f in sorted(units.items(), key=lambda x: -len(x[0])):
                if out.endswith(u):
                    self.peak = max(self.peak, float(out[:-len(u)]) * f)
                    break
            time.sleep(1)


def past_part(p: Probe, container=None, D=180) -> None:
    mem = Memory(container)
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
    published, gone, flagged = {}, set(), set()
    for day in range(D):
        for _ in range(16 if day < D - 1 else 0):
            if released < 3000:
                release(rnd.randrange(100), day)
        for _ in range(4 if advisories < 600 else 0):
            i = rnd.randrange(100)
            p.must(p.req("advisory", "POST", "/advisories", FEED, json={
                "advisory_id": f"A{advisories:03d}", "ecosystem": eco, "package": name(i),
                "ranges": [{"introduced": None, "fixed": v(latest[i] + 1)}],
                "severity": rnd.randrange(1, 100), "likelihood": 0, "day": day})[0], 201)
            published[advisories] = day
            if advisories % 9 == 0:
                p.must(p.req("exploited", "POST", f"/advisories/A{advisories:03d}/exploited",
                             FEED, json={"day": day})[0], 200)
            advisories += 1
        if day >= 3 and advisories > 9:                  # an exploit found late (since)
            a = rnd.randrange(advisories)
            if a % 9 and a not in gone and a not in flagged:
                flagged.add(a)
                r = p.req("exploited since", "POST", f"/advisories/A{a:03d}/exploited", FEED,
                          json={"day": day, "since": max(published[a], day - 3)})[0]
                p.must(r, 200)
        for _ in range(3 if advisories > 20 else 0):     # amendments
            a = rnd.randrange(advisories)
            if a not in gone:
                body = {"day": day, "severity": rnd.randrange(1, 100)} if rnd.random() < 0.5 \
                    else {"day": day, "ranges": [{"introduced": None,
                                                  "fixed": v(rnd.randint(1, 29))}]}
                p.must(p.req("amendment", "POST", f"/advisories/A{a:03d}/amendments", FEED,
                             json=body)[0], 200)
        if day % 9 == 5 and advisories > 20:             # a withdrawal
            a = rnd.randrange(advisories)
            if a not in gone:
                gone.add(a)
                p.must(p.req("withdrawal", "POST", f"/advisories/A{a:03d}/withdrawal", FEED,
                             json={"day": day})[0], 200)
        if day >= 7:                                     # acceptances of open exposures
            for e in p.must(p.req("exposures", "GET", "/exposures", OPS, params={
                    "limit": 3, "deployment_id": f"dep{rnd.randrange(300):03d}"})[0],
                    200).json()["exposures"]:
                p.must(p.req("acceptance", "POST", "/acceptances", OPS, json={
                    "deployment_id": e["deployment_id"], "advisory_id": e["advisory_id"],
                    "until": day + 30, "day": day})[0], 201)
        for d in rnd.sample(range(300), 25):
            for i in rnd.sample(list(running[d]), 3):
                running[d][i] = rnd.randint(running[d][i], latest[i])
            p.must(p.req("scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, json={
                "day": day, "packages": [{"ecosystem": eco, "package": name(i),
                                          "version": v(r)} for i, r in running[d].items()]})[0],
                   200)
        for d in rnd.sample(range(300), 6 if day >= 14 else 0):   # late scans, 1..14 back
            back = day - rnd.randint(1, 14)
            p.must(p.req("late scan", "POST", f"/deployments/dep{d:03d}/scans", SCANNER, json={
                "day": back, "packages": [{"ecosystem": eco, "package": name(i),
                                           "version": v(rnd.randint(0, r))}
                                          for i, r in running[d].items()]})[0], 200)
        for d in rnd.sample(range(300), 2):
            p.must(p.req("change", "POST", f"/deployments/dep{d:03d}/changes", OPS, json={
                "day": day, "criticality": rnd.randint(1, 5),
                "windows": sorted(rnd.sample(ALLWEEK, 3))})[0], 200)
        p.must(p.req("plan", "POST", "/plans", OPS, json={"day": day, "slots": 50})[0], 201)
    s = p.must(p.req("summary", "GET", "/summary", OPS)[0], 200).json()
    print(f"built {D} days in {time.monotonic() - t0:.0f}s: {released} releases, "
          f"{advisories} advisories, open now {s['open_exposures']}")
    largest = 0
    for day in sorted({0, D // 6, D // 3, D // 2, 2 * D // 3, 5 * D // 6, D - 2, D - 1}):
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
        for known in sorted({day, min(D - 1, day + 7), D - 1}):
            n, after = 0, None
            while True:
                params = {"limit": 500, "as_of": day, "known": known,
                          **({"after": after} if after else {})}
                r = p.must(p.req("exposures as_of+known", "GET", "/exposures", OPS,
                                 params=params)[0], 200).json()
                n += len(r["exposures"])
                if not r["has_more"]:
                    break
                last = r["exposures"][-1]
                after = f"{last['deployment_id']}/{last['advisory_id']}"
            p.must(p.req("summary as_of+known", "GET", "/summary", OPS,
                         params={"as_of": day, "known": known})[0], 200)
        p.must(p.req("deployment as_of", "GET", "/deployments/dep007", OPS,
                     params={"as_of": day})[0], 200)
    print(f"largest past listing {largest} exposures")

    def one(_):
        day = rnd.randrange(D)
        kind = rnd.randrange(5)
        if kind == 3:
            return p.req("in flight exposures as_of+known", "GET", "/exposures", OPS,
                         params={"limit": 500, "as_of": day,
                                 "known": rnd.randint(day, D - 1)})[0].status_code
        if kind == 4:
            return p.req("in flight summary as_of+known", "GET", "/summary", OPS,
                         params={"as_of": day, "known": rnd.randint(day, D - 1)})[0].status_code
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
    before = snapshot(p, D)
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
    after = snapshot(p, D)
    differ = [k for k in before if before[k] != after.get(k)]
    print(f"reads compared after re-import: {len(before)}, differ: {len(differ)}")
    if differ:
        p.over.append(("reads differ after re-import", differ[:5]))
    rng = random.Random(7)
    sample = [p.log[0], p.log[-1], *rng.sample(p.log, min(400, len(p.log)))]
    bad = [(path, key) for path, token, body, key, status, text in sample
           if p.keyed(path, token, body, key) != (status, text)]
    print(f"replayed {len(sample)} recorded responses after re-import, differ: {len(bad)}")
    if bad:
        p.over.append(("replayed responses differ", bad[:3]))
    mem.stop = True
    if container:
        print(f"peak container memory {mem.peak / 2**30:.2f} GiB")
        if mem.peak > 3 * 2**30:
            p.over.append(("memory over 3 GiB", round(mem.peak / 2**30, 2)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--part", choices=("sets", "past"), required=True)
    ap.add_argument("--k", type=int, nargs="*", default=[2, 4, 6, 8, 10])
    ap.add_argument("--chain", action="store_true", help="sets: also the deep-chain graph")
    ap.add_argument("--days", type=int, default=180, help="past: days of history (limit 180)")
    ap.add_argument("--container", help="docker container to watch for peak memory (past)")
    a = ap.parse_args()
    p = Probe(a.url)
    if a.part == "sets":
        for k in a.k:
            sets_part(p, k)
        if a.chain:
            sets_part(p, 10, chain=True)
    else:
        past_part(p, a.container, a.days)
    for label, worst in sorted(p.worst.items()):
        print(f"worst {label}: {worst:.3f}s")
    print("OVER LIMIT:", p.over[:20] if p.over else "none")
    return 1 if p.over else 0


if __name__ == "__main__":
    sys.exit(main())
