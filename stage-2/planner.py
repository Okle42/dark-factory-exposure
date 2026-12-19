"""Which upgrades go on a day's plan (spec §10, §1 rules 3 and 4).

One candidate per (deployment, package) that runs on a deployment in today's windows and has
an open exposure some newer release would close. Its target is the released version newer
than the running one that maximises

    (today's weight of the open exposures it closes) - (weight of known advisories it would
    newly expose the deployment to)

among the versions that close at least one open exposure; on a tie the newest such version.
Candidates are ranked by that value (ties: deployment id, then package) and the first
`slots` go on the plan. Every candidate closes an exposure, so a plan is short of `slots` only
when the list runs out (rule 4).
"""
from __future__ import annotations

from rules import inside, parse


def coverage(state, package: str) -> list[tuple]:
    """(version key, version, set of advisory ids whose ranges contain it) for each release of
    `package`, oldest first; cached until the package gets a release or an advisory."""
    versions = state.sorted_releases.get(package, [])
    advisories = state.by_package.get(package, [])
    stamp = (len(versions), len(advisories))
    cached = state.coverage_cache.get(package)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    table = [(key, v, frozenset(a for a in advisories if inside(key, state.ranges[a])))
             for key, v in versions]
    state.coverage_cache[package] = (stamp, table)
    return table


def new_weight(state, deployment_id: str, advisory_id: str) -> int:
    """The weight a newly opened exposure would have (never overdue on its first day)."""
    adv = state.advisories[advisory_id]
    return state.deployments[deployment_id]["criticality"] * adv["severity"] * \
        (10 if adv["exploited_day"] is not None else 1)


def plan(state, day: int, slots: int) -> list[dict]:
    """The upgrades of the plan for `day` with `slots` (see the module docstring)."""
    rows = []
    for deployment_id, held in state.exposures.items():
        row = state.deployments[deployment_id]
        if not held or day % 7 not in row["windows"]:
            continue
        by_package: dict[str, dict[str, int]] = {}
        for advisory_id, (package, _, _) in held.items():
            by_package.setdefault(package, {})[advisory_id] = \
                state.weight(deployment_id, advisory_id, day)
        for package, open_weights in by_package.items():
            ecosystem, name = package.split("/", 1)
            at = parse(ecosystem, row["packages"][package])
            open_ids = set(open_weights)
            best = None
            for key, target, containing in coverage(state, package):
                if not at < key:
                    continue
                closed = open_ids - containing
                if not closed:
                    continue
                value = sum(open_weights[a] for a in closed) - \
                    sum(new_weight(state, deployment_id, a) for a in containing - open_ids)
                if best is None or value >= best[0]:
                    best = (value, target)
            if best is not None:
                rows.append((-best[0], deployment_id, ecosystem, name, best[1]))
    rows.sort(key=lambda r: r[:4])
    return [{"deployment_id": d, "ecosystem": e, "package": p, "version": v}
            for _, d, e, p, v in rows[:slots]]
