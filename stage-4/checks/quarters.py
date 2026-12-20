"""Stage-4 quarter loss of a running service against the stage-4 starting policy.

Plays world_4.make_quarter(seed, profile=...) quarters against --url (world_4.audit: every
record, the summary, reads of the past with as_of, and with as_of+known) and reports per
quarter: the service's loss, the stage-4 starting policy's loss on the same quarter (computed
offline in this tool and itself held to world_4's plan rules: rule 3 with requirements, rule
4 with sets not counting accepted exposures, yanks, freezes, slots), the gain in percent, the
slowest request; then mean, worst and max-size gains beside stage 3's held-back 74.74%.

The policy is stage 3's (tie rules T1-T5 below) over the exposures the service shows now
(opened_day as first moment, fix_by from the severity of the plan's day, exploited_day as
flagged, `since` included), leaving off every exposure accepted on the plan's day.

Quarters are SEED:PROFILE (profile standard|shared|staggered|interrupted).

  python quarters.py --url U --quarters 1 2:shared 3:staggered --max 4 [--oracle]
  python quarters.py --reference-only --quarters 1

Tie rules for the policy (the text leaves them open; the Builder's T1-T5 of the stage-3
handoff thread, adopted as written): the set step takes, by iterative deepening on the set
size, the first complete set in depth-first order where the exposure's package goes to each
closer oldest first; each step mends the first broken requirement (packages in (ecosystem,
name) order, each release's requirements in listed order, a requirement counting when its
requiring or required package moved), first by moving the required package to each of its
newer releases inside the range, oldest first, then the requiring package to each of its
newer releases, oldest first; packages already in the set or already planned for that
deployment do not move again; a branch over `slots` is cut.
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
import world_4 as w  # noqa: E402

STAGE3_HELD_GAIN = 74.74
MAX_SET = 12          # deepest set the policy search tries (bounded; reported if ever hit)
HIT_BOUND = [0]
SETS = [0]           # set steps the policy took (per run)


def upgrade(world, d, key, v):
    return {"deployment_id": d, **world.named(key), "version": v}


def allowed(world, plan, slots, extra) -> bool:
    """Rule 3 for adding `extra` (upgrades of one deployment) to `plan` together."""
    trial = plan + extra
    if world.cost(trial) > slots:
        return False
    return world.broken(extra[0]["deployment_id"], trial) is None


def first_broken(world, d, upgrades):
    """As world_3.World.broken, in a fixed order: packages by (ecosystem, name), each
    release's requirements as listed."""
    running = dict(world.reported[d] or {})
    moved = set()
    for u in upgrades:
        if u["deployment_id"] == d:
            running[world.key_of(u)] = u["version"]
            moved.add(world.key_of(u))
    for key in sorted(running, key=lambda k: tuple(k.split("/", 1))):
        v = running[key]
        for dep, wanted in world.needs(key, v):
            if (key in moved or dep in moved) and \
                    not w.holds(dep.split("/")[0], running.get(dep), wanted):
                return key, v, dep, wanted, running.get(dep)
    return None


def fewest_set(world, plan, slots, done, d, key, closers):
    """The fewest-upgrade set of deployment `d` that moves `key` to one of `closers` and that
    rule 3 allows to be added to `plan` together (tie rule in the module docstring)."""
    running = world.reported[d] or {}

    def newer(package):
        if (d, package) in done or package not in running:
            return []
        return sorted((v for v in world.targets(package)
                       if world.older(package, running[package], v)),
                      key=lambda v: w.order(package.split("/")[0], v))   # oldest first (T4)

    level = [{key: v} for v in closers]
    seen = set()
    for _size in range(1, MAX_SET + 1):
        found, nxt = [], []
        for chosen in level:
            frozen = frozenset(chosen.items())
            if frozen in seen:
                continue
            seen.add(frozen)
            extra = [upgrade(world, d, k, v) for k, v in chosen.items()]
            if world.cost(plan + extra) > slots:
                continue                     # slots only grow as a set grows
            problem = first_broken(world, d, plan + extra)
            if problem is None:
                found.append(chosen)
                continue
            holder, _, dep, wanted, _ = problem
            if dep not in chosen:
                for v in newer(dep):
                    if w.holds(dep.split("/")[0], v, wanted):
                        nxt.append({**chosen, dep: v})
            if holder not in chosen:
                for v in newer(holder):
                    nxt.append({**chosen, holder: v})
        if found:
            return found[0]          # breadth-first in ordered expansion = depth-first order
        if not nxt:
            return None
        level = nxt
    HIT_BOUND[0] += 1
    return None


def policy4(world, slots: int) -> list[dict]:
    """Stage 4 "A starting policy": stage 3's, accepted exposures left off the list."""
    day = world.day
    ranked = []
    for row in world.shown():
        d, a = row["deployment_id"], row["advisory_id"]
        if row["accepted_until"] is not None or not world.windowed(d):
            continue
        key = world.key_of(row)
        e = {"package": key, "version": world.reported[d][key], "opened_day": row["opened_day"]}
        closers = sorted(world.closers(a, e), key=lambda v: w.order(key.split("/")[0], v))
        if not closers:
            continue
        adv = world.advisories[a]
        wt = w.weight(world.criticality(d, day), world.severity_on(a, day),
                      adv["exploited_day"], day, row["fix_by"])
        ranked.append((-wt, d, a, key, closers))
    ranked.sort(key=lambda r: r[:3])
    plan, done = [], set()
    while True:
        added = False
        for _, d, _, key, closers in ranked:
            if (d, key) in done:
                continue
            for v in closers:
                u = upgrade(world, d, key, v)
                if allowed(world, plan, slots, [u]):
                    plan.append(u)
                    done.add((d, key))
                    added = True
                    break
            if added:
                break                       # walk the list again
        if added:
            continue
        for _, d, _, key, closers in ranked:
            if (d, key) in done:
                continue
            chosen = fewest_set(world, plan, slots, done, d, key, closers)
            if chosen:
                SETS[0] += 1
                for k, v in sorted(chosen.items()):
                    plan.append(upgrade(world, d, k, v))
                    done.add((d, k))
                added = True
                break
        if not added:
            return plan


class Stub:
    """Accepts everything and plans with policy4; world_4's own plan checks (rules 3 and 4
    with sets, slots, yanks, freezes) run on every policy plan."""
    calls, slowest = 0, 0.0
    world = None

    def reset(self, body):
        pass

    def post(self, path, token, body, key):
        if path == "/plans":
            return 201, {"plan": {"day": body["day"], "slots": body["slots"],
                                  "upgrades": policy4(self.world, body["slots"])}}
        return (201 if path in ("/releases", "/advisories", "/freezes", "/acceptances") else 200), {}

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
        want = policy4(self, slots)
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


def parse_q(text: str):
    seed, _, profile = text.partition(":")
    return int(seed), profile or "standard"


def quarter_of(seed, profile, big):
    return w.make_quarter(seed, profile=profile, **(w.largest(profile) if big else {}))


def reference_loss(q) -> int:
    world = Reference(q, Stub())
    world.play()
    return world.result.loss


def play(url, q, oracle) -> dict:
    """`loss` only when the play and the full audit (reads of the past included) pass;
    `loss_played` and `plans_differ` survive an audit failure so plans can still be judged."""
    http = w.Http(url)
    entry = {}
    started = time.monotonic()
    try:
        world = (Oracle if oracle else w.World)(q, http)
        world.mismatches = []
        world.play()
        if oracle:
            entry["plans_differ"] = len(world.mismatches)
            entry["first_differences"] = world.mismatches[:2]
        entry["loss_played"] = world.result.loss
        w.audit(world)
        entry["loss"] = world.result.loss
    except Exception as error:  # noqa: BLE001
        entry.update(loss=None, broke=f"{type(error).__name__}: {error}"[:400])
    entry.update(calls=http.calls, slowest_s=round(http.slowest, 3),
                 wall_s=round(time.monotonic() - started, 1))
    http.close()
    return entry


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    ap.add_argument("--quarters", nargs="*", default=["1", "2:shared", "3:interrupted"])
    ap.add_argument("--max", nargs="*", default=["4"], help="SEED:PROFILE at the largest size")
    ap.add_argument("--oracle", action="store_true")
    ap.add_argument("--reference-only", action="store_true")
    ap.add_argument("--json")
    args = ap.parse_args()
    rows = []
    for text, big in [(t, False) for t in args.quarters] + [(t, True) for t in args.max]:
        seed, profile = parse_q(text)
        q = quarter_of(seed, profile, big)
        t0 = time.monotonic()
        SETS[0] = 0
        row = {"seed": seed, "profile": profile, "size": "max" if big else "default",
               "loss_policy": reference_loss(q),
               "policy_s": round(time.monotonic() - t0, 1), "policy_set_steps": SETS[0]}
        if not args.reference_only:
            row.update(play(args.url, q, args.oracle))
            if row["loss"] is not None:
                row["gain_pct"] = round(100 * (row["loss_policy"] - row["loss"]) /
                                        row["loss_policy"], 2)
        rows.append(row)
        print(json.dumps(row), flush=True)
    if HIT_BOUND[0]:
        print(f"NOTE: the policy's set search hit its bound ({MAX_SET}) {HIT_BOUND[0]} times")
    done = [r for r in rows if r.get("gain_pct") is not None]
    if done:
        gains = [r["gain_pct"] for r in done]
        print(f"SUMMARY quarters={len(rows)} played_ok={len(done)} "
              f"mean_gain_pct={sum(gains) / len(gains):.2f} worst_gain_pct={min(gains):.2f} "
              f"max_size_gain_pct={[r['gain_pct'] for r in done if r['size'] == 'max']} "
              f"stage3_held_gain_pct={STAGE3_HELD_GAIN} "
              f"slowest_s={max(r['slowest_s'] for r in rows)} "
              f"broken={[r['seed'] for r in rows if r.get('loss') is None]}")
    elif not args.reference_only:
        print(f"SUMMARY all {len(rows)} quarters broke")
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(rows, indent=1))
    return 0 if args.reference_only or len(done) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
