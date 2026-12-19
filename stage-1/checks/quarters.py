"""Quarter loss of a running service against the §14 starting policy (stage 1).

Plays world_1.make_quarter(seed) quarters against the service at --url and reports, per
quarter: the service's loss, the §14 policy's loss on the same quarter (computed offline,
in this tool, with no service), the gain over §14 in percent, the slowest request, and the
quarter's audit result. Then the mean gain, the worst quarter and the largest-size quarter.

  python quarters.py --url http://127.0.0.1:8080 --seeds 1 2 3 --max-seeds 4
  python quarters.py --url ... --oracle          # also require every plan to equal §14
  python quarters.py --reference-only --seeds 1  # §14 loss only, no service

Run with the challenge repo's .venv python (needs httpx). EXPOSURE_TEST points at
challenges/exposure/test when this file is not inside the default layout.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve()
DEFAULT_TEST = pathlib.Path("/Users/Shared/DarkFactoryFinal-20261219-2227/"
                            "starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, os.environ.get("EXPOSURE_TEST", str(DEFAULT_TEST)))
import world_1 as w  # noqa: E402


def policy14(world: "w.World", slots: int) -> list[dict]:
    """The §14 starting policy on the world's own account of what the service was told."""
    day = world.day
    rows = []
    for d, a, e in world.pairs():
        if not world.windowed(d):
            continue
        closers = world.closers(a, e)
        if not closers:
            continue
        adv = world.advisories[a]
        due = w.fix_by(e["opened_day"], adv["severity"])
        wt = w.weight(world.criticality(d, day), adv["severity"], adv["exploited_day"], day, due)
        oldest = min(closers, key=w.version)
        rows.append((-wt, d, a, e["package"], oldest))
    rows.sort()
    plan, done = [], set()
    for _, d, _, pkg, v in rows:
        if len(plan) >= slots:
            break
        if (d, pkg) in done:
            continue
        done.add((d, pkg))
        plan.append({"deployment_id": d, "package": pkg, "version": v})
    return plan


class Stub:
    """Stands in for a service that accepts everything; used for the offline §14 loss."""
    calls, slowest = 0, 0.0

    def reset(self, body):
        pass

    def post(self, path, token, body, key):
        return (201 if path in ("/releases", "/advisories", "/plans") else 200), {}

    def close(self):
        pass


class Reference(w.World):
    """World whose plans come from policy14 instead of a service."""

    def plan(self, slots):
        self.send("/plans", self.ops, {"day": self.day, "slots": slots}, 201)
        for u in policy14(self, slots):
            self.truth[u["deployment_id"]][u["package"]] = u["version"]

    def compare(self):
        pass


class Oracle(w.World):
    """World that also requires every service plan to equal policy14, upgrade for upgrade."""
    mismatches: list

    def plan(self, slots):
        want = policy14(self, slots)
        self.service_plan = None
        orig = self.send

        def send(path, token, body, *expected):
            answer = orig(path, token, body, *expected)
            if path == "/plans":
                self.service_plan = answer
            return answer
        self.send = send
        try:
            super().plan(slots)
        finally:
            del self.send
        got = [{k: u.get(k) for k in ("deployment_id", "package", "version")}
               for u in self.service_plan["plan"]["upgrades"]]
        if got != want:
            self.mismatches.append({"day": self.day, "slots": slots,
                                    "got": got[:5], "want": want[:5],
                                    "len_got": len(got), "len_want": len(want)})


def quarter_of(seed: int, big: bool) -> dict:
    return w.make_quarter(seed, **(w.largest() if big else {}))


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
            entry["plans_differ_from_14"] = len(world.mismatches)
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
    ap.add_argument("--max-seeds", type=int, nargs="*", default=[4],
                    help="seeds played at the largest size the spec allows")
    ap.add_argument("--oracle", action="store_true")
    ap.add_argument("--reference-only", action="store_true")
    ap.add_argument("--json", help="write the full result here")
    args = ap.parse_args()
    rows = []
    for seed, big in [(s, False) for s in args.seeds] + [(s, True) for s in args.max_seeds]:
        q = quarter_of(seed, big)
        row = {"seed": seed, "size": "max" if big else "default",
               "loss_14": reference_loss(q)}
        if not args.reference_only:
            row.update(play(args.url, q, args.oracle))
            if row["loss"] is not None:
                row["gain_pct"] = round(100 * (row["loss_14"] - row["loss"]) / row["loss_14"], 2)
        rows.append(row)
        print(json.dumps(row), flush=True)
    done = [r for r in rows if r.get("gain_pct") is not None]
    if done:
        gains = [r["gain_pct"] for r in done]
        print(f"SUMMARY quarters={len(rows)} played_ok={len(done)} "
              f"mean_gain_pct={sum(gains) / len(gains):.2f} worst_gain_pct={min(gains):.2f} "
              f"max_size_gain_pct={[r['gain_pct'] for r in done if r['size'] == 'max']} "
              f"slowest_s={max(r['slowest_s'] for r in rows)} "
              f"broken={[r['seed'] for r in rows if r.get('loss') is None]}")
    elif not args.reference_only:
        print(f"SUMMARY all {len(rows)} quarters broke")
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(rows, indent=1))
    return 0 if args.reference_only or len(done) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
