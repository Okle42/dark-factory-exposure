"""Stage-3 export -> stage-4 import (stage-4.md "Upgrades").

Plays the first --stop days of a world_3 quarter against a real stage-3 service (--s3),
records every POST and its answer, exports, imports the document into the stage-4 service
(--s4), then:
  1. replays every recorded POST (same caller, key and body; the caller's current token) and
     requires the first answer exactly, status and body;
  2. checks nothing was amended, withdrawn or accepted (amended_day, withdrawn_day and
     accepted_until null), reads of the past are what the stage-3 service showed, a scan
     dated before the highest day the document records is 409 stale_time, and `known`
     below that day is 422 while at it is 200;
  3. plays the rest of the quarter on stage 4 with world_3's rules and audits it;
  4. a foreign document is 422 and changes nothing.

  python import_check.py --s3 http://127.0.0.1:P3 --s4 http://127.0.0.1:P4 [--seed 5 --stop 30]
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

DEFAULT_TEST = pathlib.Path("/Users/Shared/DarkFactoryFinal-20261219-2227/"
                            "starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, os.environ.get("EXPOSURE_TEST", str(DEFAULT_TEST)))
import world_3 as w  # noqa: E402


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


def known_floor(http, ops, top, fails, when):
    for path in ("/exposures", "/summary"):
        below = status(http, path, ops, as_of=top - 1, known=top - 1)
        at = status(http, path, ops, as_of=top - 1, known=top)
        if below != (422, "validation_failed") or at[0] != 200:
            fails.append(f"{when}: {path} as_of {top - 1} known {top - 1} -> {below}, "
                         f"known {top} -> {at}")


def main() -> int:  # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    ap = argparse.ArgumentParser()
    ap.add_argument("--s3", required=True)
    ap.add_argument("--s4", required=True)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--stop", type=int, default=30)
    a = ap.parse_args()
    fails = []
    q = w.make_quarter(a.seed, profile="shared")
    s3 = Recording(a.s3)
    world = w.World(q, s3)
    for _ in range(a.stop):
        world.step()
    top = max(b["day"] for _, _, b, _, _ in s3.log if isinstance(b, dict) and "day" in b)
    ops = world.ops
    past = {d: s3.get("/exposures", ops, limit=500, as_of=d)["exposures"]
            for d in (0, top // 2, top - 1, top)}
    doc = s3.client.get("/_test/export", timeout=20)
    assert doc.status_code == 200, doc.text[:200]
    doc = doc.json()
    s4 = w.Http(a.s4)
    r = s4.client.post("/_test/import", json=doc, timeout=20)
    if r.status_code != 204:
        print(f"FAIL import answered {r.status_code} {r.text[:300]}")
        return 1
    replayed = mismatched = 0
    for path, token, body, key, answer in s3.log:
        again = s4.post(path, world.now(token), body, key)
        replayed += 1
        if again != answer:
            mismatched += 1
            if mismatched <= 3:
                fails.append(f"replay {path} {body} key={key}: first {answer}, now {again}")
    print(f"replayed {replayed} responses, {mismatched} differ; highest recorded day {top}")
    for d, want in past.items():
        got = s4.get("/exposures", ops, limit=500, as_of=d)["exposures"]
        got = [{k: row.get(k) for k in want[0]} for row in got] if want else got
        if got != want:
            fails.append(f"as_of {d}: {len(got)} rows differ from stage 3's {len(want)}")
    rows = s4.get("/exposures", ops, limit=500)["exposures"]
    if any(x.get("accepted_until", "missing") is not None for x in rows):
        fails.append("imported exposures carry accepted_until other than null")
    seen = set()
    for x in rows[:50]:
        if x["advisory_id"] not in seen:
            seen.add(x["advisory_id"])
            adv = s4.get(f"/advisories/{x['advisory_id']}", ops)["advisory"]
            if adv.get("amended_day", "missing") is not None or \
                    adv.get("withdrawn_day", "missing") is not None:
                fails.append(f"imported advisory {adv['advisory_id']} amended/withdrawn: {adv}")
    dep_id = next(iter(world.deployments))
    running = s4.get(f"/deployments/{dep_id}", ops)["deployment"]["packages"]
    r = s4.client.post(f"/deployments/{dep_id}/scans", json={"day": top - 1, "packages": running},
                       headers={"Authorization": f"Bearer {world.scanner}",
                                "Idempotency-Key": "import-check-late-scan"}, timeout=20)
    got = (r.status_code, r.json().get("error", {}).get("code") if r.content else None)
    if got != (409, "stale_time"):
        fails.append(f"a scan dated {top - 1} after import answered {got}")
    known_floor(s4, ops, top, fails, "after import")
    world.service = s4
    try:
        world.play()
        w.audit(world)
        print(f"continued to day {world.day} on stage 4; loss {world.result.loss}; "
              f"slowest {s4.slowest:.3f}s")
    except Exception as error:  # noqa: BLE001
        fails.append(f"continuing on stage 4 broke: {type(error).__name__}: {error}"[:400])
    known_floor(s4, ops, top, fails, "after the quarter")
    before = s4.client.get("/_test/export", timeout=20).content
    for foreign in ({}, {"format": "x"}, [1], {**doc, "extra": 1}):
        r = s4.client.post("/_test/import", json=foreign, timeout=20)
        if r.status_code != 422:
            fails.append(f"foreign document answered {r.status_code}")
    if s4.client.get("/_test/export", timeout=20).content != before:
        fails.append("a refused import changed the state")
    print("FAILS:", fails if fails else "none")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
