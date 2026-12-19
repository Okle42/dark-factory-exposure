"""Stage-2 quarter loss of a running service against the stage-2 starting policy.

Plays world_2.make_quarter(seed) quarters against --url and reports per quarter: the
service's loss, the stage-2 starting policy's loss on the same quarter (computed offline in
this tool, no service), the gain over it in percent, the slowest request and the audit
result; then the mean gain, the worst quarter and the largest-size quarters.

  python quarters.py --url http://127.0.0.1:PORT --seeds 1 2 3 --max-seeds 4 [--oracle]
  python quarters.py --reference-only --seeds 1

--oracle also requires every plan to equal the stage-2 starting policy, upgrade for upgrade
(order-insensitive within the plan). --stage1-gain prints the stage-1 gain beside it.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time

DEFAULT_TEST = pathlib.Path("/Users/Shared/DarkFactoryFinal-20261219-2227/"
                            "starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, os.environ.get("EXPOSURE_TEST", str(DEFAULT_TEST)))
import world_1  # noqa: E402
import world_2 as w  # noqa: E402

STAGE1_HELD_GAIN = 50.72   # stage 1's accepted held-back mean gain over §14


def policy2(world: "w.World", slots: int) -> list[dict]:
    """Stage 2 "A starting policy": §14 with ecosystems, slot sharing, freezes and yanks."""
    day = world.day
    rows = []
    for d, a, e in world.pairs():
        if not world.windowed(d):            # windows and freezes
            continue
        adv = world.advisories[a]
        due = w.fix_by(e["opened_day"], adv["severity"])
        wt = w.weight(world.criticality(d, day), adv["severity"], adv["exploited_day"], day, due)
        rows.append((-wt, d, a, e))
    rows.sort(key=lambda r: r[:3])
    plan, done, groups, used = [], set(), set(), 0
    for _, d, a, e in rows:
        key = e["package"]                   # "<ecosystem>/<package>"
        if (d, key) in done:
            continue
        eco = key.split("/")[0]
        closers = sorted(world.closers(a, e), key=lambda v: w.order(eco, v))
        for v in closers:
            if eco == "plain":
                cost = 1
            else:
                cost = 0 if (key, w.order(eco, v)) in groups else 1
            if used + cost <= slots:
                used += cost
                if eco != "plain":
                    groups.add((key, w.order(eco, v)))
                done.add((d, key))
                plan.append({"deployment_id": d, **world.named(key), "version": v})
                break
    return plan


class Stub:
    """A service that accepts everything and plans with policy2; used for the offline
    policy loss. world_2's own plan checks (rules 3 and 4 in slots, yanks, freezes) run
    on every policy plan, so the oracle itself is held to the rules."""
    calls, slowest = 0, 0.0
    world = None

    def reset(self, body):
        pass

    def post(self, path, token, body, key):
        if path == "/plans":
            return 201, {"plan": {"day": body["day"], "slots": body["slots"],
                                  "upgrades": policy2(self.world, body["slots"])}}
        return (201 if path in ("/releases", "/advisories", "/freezes") else 200), {}

    def close(self):
        pass


class Reference(w.World):
    def __init__(self, quarter, service):
        service.world = self
        super().__init__(quarter, service)

    def compare(self):
        pass


def canon(u):
    return (u.get("deployment_id"), u.get("ecosystem"), u.get("package"), u.get("version"))


class Oracle(w.World):
    mismatches: list

    def plan(self, slots):
        want = policy2(self, slots)
        captured = {}
        orig = self.send

        def send(path, token, body, *expected):
            answer = orig(path, token, body, *expected)
            if path == "/plans":
                captured["plan"] = answer
            return answer
        self.send = send
        try:
            super().plan(slots)
        finally:
            del self.send
        got = sorted(canon(u) for u in captured["plan"]["plan"]["upgrades"])
        exp = sorted(canon(u) for u in want)
        if got != exp:
            self.mismatches.append({"day": self.day, "slots": slots,
                                    "only_service": [x for x in got if x not in exp][:4],
                                    "only_policy": [x for x in exp if x not in got][:4]})


def quarter_of(seed: int, big: bool) -> dict:
    return w.make_quarter(seed, **(world_1.largest() if big else {}))


def reference_loss(q: dict) -> int:
    world = Reference(q, Stub())
    world.play()
    return world.result.loss


def play(url: str, q: dict, oracle: bool) -> dict:
    http = w.Http(url)
    entry = {}
    started = time.monotonic()
    try:
        world = (Oracle if oracle else w.World)(q, http)
        world.mismatches = []
        world.play()
        w.audit(world)
        entry["loss"] = world.result.loss
        if oracle:
            entry["plans_differ"] = len(world.mismatches)
            entry["first_differences"] = world.mismatches[:2]
    except Exception as error:  # noqa: BLE001
        entry.update(loss=None, broke=f"{type(error).__name__}: {error}"[:400])
    entry.update(calls=http.calls, slowest_s=round(http.slowest, 3),
                 wall_s=round(time.monotonic() - started, 1))
    http.close()
    return entry


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    ap.add_argument("--seeds", type=int, nargs="*", default=[1, 2, 3])
    ap.add_argument("--max-seeds", type=int, nargs="*", default=[4])
    ap.add_argument("--oracle", action="store_true")
    ap.add_argument("--reference-only", action="store_true")
    ap.add_argument("--json")
    args = ap.parse_args()
    rows = []
    for seed, big in [(s, False) for s in args.seeds] + [(s, True) for s in args.max_seeds]:
        q = quarter_of(seed, big)
        row = {"seed": seed, "size": "max" if big else "default", "loss_policy": reference_loss(q)}
        if not args.reference_only:
            row.update(play(args.url, q, args.oracle))
            if row["loss"] is not None:
                row["gain_pct"] = round(100 * (row["loss_policy"] - row["loss"]) /
                                        row["loss_policy"], 2)
        rows.append(row)
        print(json.dumps(row), flush=True)
    done = [r for r in rows if r.get("gain_pct") is not None]
    if done:
        gains = [r["gain_pct"] for r in done]
        print(f"SUMMARY quarters={len(rows)} played_ok={len(done)} "
              f"mean_gain_pct={sum(gains) / len(gains):.2f} worst_gain_pct={min(gains):.2f} "
              f"max_size_gain_pct={[r['gain_pct'] for r in done if r['size'] == 'max']} "
              f"stage1_held_gain_pct={STAGE1_HELD_GAIN} "
              f"slowest_s={max(r['slowest_s'] for r in rows)} "
              f"broken={[r['seed'] for r in rows if r.get('loss') is None]}")
    elif not args.reference_only:
        print(f"SUMMARY all {len(rows)} quarters broke")
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(rows, indent=1))
    return 0 if args.reference_only or len(done) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
