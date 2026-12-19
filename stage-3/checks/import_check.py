"""Stage-2 export -> stage-3 import (stage-3.md "Upgrades").

Plays the first --stop days of a world_2 quarter against a real stage-2 service (--s2),
records every POST and its answer, exports, imports the document into the stage-3 service
(--s3), then:
  1. replays every recorded POST (same caller, key and body; the caller's current token) and
     requires the first answer exactly, status and body;
  2. checks every package keeps its ecosystem, releases require nothing (every exposure's
     `via` is its own package: nothing requires anything), and the as_of floor: as_of below
     the highest day the document records is 422 validation_failed, at it is 200 on
     /exposures, /summary and /deployments/{id};
  3. plays the rest of the quarter on stage 3 with world_2's rules and audits it, then
     checks the floor still holds;
  4. a foreign document is 422 and changes nothing.

  python import_check.py --s2 http://127.0.0.1:P2 --s3 http://127.0.0.1:P3 [--seed 5 --stop 30]
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

DEFAULT_TEST = pathlib.Path("/Users/Shared/DarkFactoryFinal-20261219-2227/"
                            "starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, os.environ.get("EXPOSURE_TEST", str(DEFAULT_TEST)))
import world_2 as w  # noqa: E402


class Recording(w.Http):
    def __init__(self, url):
        super().__init__(url)
        self.log = []

    def post(self, path, token, body, key):
        answer = super().post(path, token, body, key)
        self.log.append((path, token, body, key, answer))
        return answer


def status(http, path, token, **params):
    r = http.client.get(path, params=params, headers={"Authorization": f"Bearer {token}"},
                        timeout=20)
    try:
        return r.status_code, r.json().get("error", {}).get("code")
    except Exception:  # noqa: BLE001
        return r.status_code, None


def floor(http, ops, dep, top, fails, when):
    for path in ("/exposures", "/summary", f"/deployments/{dep}"):
        below = status(http, path, ops, as_of=top - 1)
        at = status(http, path, ops, as_of=top)
        if below != (422, "validation_failed") or at[0] != 200:
            fails.append(f"{when}: {path} as_of {top - 1} -> {below}, as_of {top} -> {at}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--s2", required=True)
    ap.add_argument("--s3", required=True)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--stop", type=int, default=30)
    a = ap.parse_args()
    fails = []
    q = w.make_quarter(a.seed)
    s2 = Recording(a.s2)
    world = w.World(q, s2)
    for _ in range(a.stop):
        world.step()
    top = max(b["day"] for _, _, b, _, _ in s2.log if isinstance(b, dict) and "day" in b)
    doc = s2.client.get("/_test/export", timeout=20)
    assert doc.status_code == 200, doc.text[:200]
    doc = doc.json()
    s3 = w.Http(a.s3)
    r = s3.client.post("/_test/import", json=doc, timeout=20)
    if r.status_code != 204:
        print(f"FAIL import answered {r.status_code} {r.text[:300]}")
        return 1
    ops = world.ops
    dep_id = next(iter(world.deployments))
    before_dep = s2.get(f"/deployments/{dep_id}", ops)["deployment"]
    replayed = mismatched = 0
    for path, token, body, key, answer in s2.log:
        again = s3.post(path, world.now(token), body, key)
        replayed += 1
        if again != answer:
            mismatched += 1
            if mismatched <= 3:
                fails.append(f"replay {path} {body} key={key}: first {answer}, now {again}")
    print(f"replayed {replayed} responses, {mismatched} differ; highest recorded day {top}")
    dep = s3.get(f"/deployments/{dep_id}", ops)["deployment"]
    if dep["packages"] != before_dep["packages"]:
        fails.append(f"packages changed: {before_dep['packages'][:3]} -> {dep['packages'][:3]}")
    rows = s3.get("/exposures", ops, limit=500)["exposures"]
    ecos = sorted({x.get("ecosystem") for x in rows})
    if len(ecos) < 2:
        fails.append(f"expected several ecosystems among imported exposures, got {ecos}")
    odd = [x for x in rows if x.get("via") != [x["package"]]]
    if odd:
        fails.append(f"imported exposures whose via is not their own package: {odd[:2]}")
    floor(s3, ops, dep_id, top, fails, "after import")
    world.service = s3
    try:
        world.play()
        w.audit(world)
        print(f"continued to day {world.day} on stage 3; loss {world.result.loss}; "
              f"slowest {s3.slowest:.3f}s")
    except Exception as error:  # noqa: BLE001
        fails.append(f"continuing on stage 3 broke: {type(error).__name__}: {error}"[:400])
    floor(s3, ops, dep_id, top, fails, "after the quarter")
    before = s3.client.get("/_test/export", timeout=20).content
    for foreign in ({}, {"format": "x"}, [1], {**doc, "extra": 1}):
        r = s3.client.post("/_test/import", json=foreign, timeout=20)
        if r.status_code != 422:
            fails.append(f"foreign document answered {r.status_code}")
    if s3.client.get("/_test/export", timeout=20).content != before:
        fails.append("a refused import changed the state")
    print("FAILS:", fails if fails else "none")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
