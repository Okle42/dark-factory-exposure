"""Stage-1 export -> stage-2 import (stage-2.md "Upgrades").

Plays the first --stop days of a world_1 quarter against a real stage-1 service (--s1),
records every POST and its answer, exports it, imports the document into the stage-2
service (--s2), then:
  1. replays every recorded POST (same caller, same key, same body; the caller's current
     token) and requires the first answer exactly, status and body;
  2. plays the rest of the quarter against stage 2 with world_1's rules and audits it;
  3. checks that every package shows as `plain` and that a foreign document is 422.

  python import_check.py --s1 http://127.0.0.1:P1 --s2 http://127.0.0.1:P2 [--seed 5 --stop 30]
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

import httpx

DEFAULT_TEST = pathlib.Path("/Users/Shared/DarkFactoryFinal-20261219-2227/"
                            "starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, os.environ.get("EXPOSURE_TEST", str(DEFAULT_TEST)))
import world_1 as w  # noqa: E402


class Recording(w.Http):
    def __init__(self, url):
        super().__init__(url)
        self.log = []

    def post(self, path, token, body, key):
        answer = super().post(path, token, body, key)
        self.log.append((path, token, body, key, answer))
        return answer


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--s1", required=True)
    ap.add_argument("--s2", required=True)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--stop", type=int, default=30)
    a = ap.parse_args()
    fails = []
    q = w.make_quarter(a.seed)
    s1 = Recording(a.s1)
    world = w.World(q, s1)
    for _ in range(a.stop):
        world.step()
    doc = s1.client.get("/_test/export", timeout=10)
    assert doc.status_code == 200, doc.text[:200]
    doc = doc.json()
    s2 = w.Http(a.s2)
    r = s2.client.post("/_test/import", json=doc, timeout=10)
    if r.status_code != 204:
        print(f"FAIL import answered {r.status_code} {r.text[:300]}")
        return 1
    replayed = mismatched = 0
    for path, token, body, key, answer in s1.log:
        again = s2.post(path, world.now(token), body, key)
        replayed += 1
        if again != answer:
            mismatched += 1
            if mismatched <= 3:
                fails.append(f"replay {path} {body} key={key}: first {answer}, now {again}")
    print(f"replayed {replayed} responses, {mismatched} differ")
    ops = world.ops
    dep = s2.get(f"/deployments/{next(iter(world.deployments))}", ops)["deployment"]
    if any(p.get("ecosystem") != "plain" for p in dep["packages"]):
        fails.append(f"imported packages not plain: {dep['packages'][:3]}")
    rows = s2.get("/exposures", ops, limit=500)["exposures"]
    if not rows or any(x.get("ecosystem") != "plain" for x in rows):
        fails.append(f"imported exposures not all plain ({len(rows)} rows)")
    world.service = s2
    try:
        world.play()
        w.audit(world)
        print(f"continued to day {world.day} on stage 2; loss {world.result.loss}; "
              f"slowest {s2.slowest:.3f}s")
    except Exception as error:  # noqa: BLE001
        fails.append(f"continuing on stage 2 broke: {type(error).__name__}: {error}"[:400])
    before = s2.client.get("/_test/export", timeout=10).content
    for foreign in ({}, {"format": "x"}, [1], {**doc, "extra": 1}):
        r = s2.client.post("/_test/import", json=foreign, timeout=10)
        if r.status_code != 422:
            fails.append(f"foreign document answered {r.status_code}")
    if s2.client.get("/_test/export", timeout=10).content != before:
        fails.append("a refused import changed the state")
    print("FAILS:", fails if fails else "none")
    return 1 if fails else 0


if __name__ == "__main__":
    httpx  # noqa: B018
    sys.exit(main())
