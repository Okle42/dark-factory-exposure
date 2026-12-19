"""Which upgrades go on a day's plan (spec §10, §1 rules 3 and 4, stage 2 "Plans").

The stage-2 starting policy: list each open exposure on a deployment in today's windows and
not frozen today, which some released, unyanked version newer than the running one would
close. Rank by weight on the plan's day, highest first; ties by deployment id, then advisory
id. Walk the whole list: when the plan has no upgrade yet for that deployment and package,
add one to the oldest such version that closes the exposure and keeps the plan within
`slots` slots, naming the release as it was released; when none fits, pass it over.

Slots: every `plain` upgrade takes one; the upgrades of one package of another ecosystem to
the same version take one together.
"""
from __future__ import annotations

from rules import inside, parse


def closers(state, deployment_id: str, advisory_id: str) -> list[tuple]:
    """(key, version as released) of the released, unyanked versions newer than the running
    one that lie outside every range of the advisory, oldest first."""
    package, running, _ = state.exposures[deployment_id][advisory_id]
    ecosystem = package.split("/", 1)[0]
    at = parse(ecosystem, running)
    versions = state.sorted_releases.get(package, [])
    yanked = state.yanked.get(package, ())
    stamp = (advisory_id, at, len(versions), len(yanked))
    found = state.closer_cache.get(stamp)
    if found is None:
        ranges = state.ranges[advisory_id]
        found = [(key, v) for key, v in versions
                 if at < key and key not in yanked and not inside(key, ranges)]
        if len(state.closer_cache) > 500_000:
            state.closer_cache.clear()
        state.closer_cache[stamp] = found
    return found


def plan(state, day: int, slots: int) -> list[dict]:
    """The upgrades of the plan for `day` with `slots` (see the module docstring)."""
    ranked = []
    for deployment_id, held in state.exposures.items():
        if not held or day % 7 not in state.deployments[deployment_id]["windows"] or \
                state.frozen(deployment_id, day):
            continue
        for advisory_id in held:
            options = closers(state, deployment_id, advisory_id)
            if options:
                ranked.append((-state.weight(deployment_id, advisory_id, day), deployment_id,
                               advisory_id, held[advisory_id][0], options))
    ranked.sort(key=lambda row: row[:3])
    upgrades, done, shared, used = [], set(), set(), 0
    for _, deployment_id, _, package, options in ranked:
        if (deployment_id, package) in done:
            continue
        plain = package.startswith("plain/")
        for key, version in options:
            cost = 1 if plain or (package, key) not in shared else 0
            if used + cost <= slots:
                used += cost
                if not plain:
                    shared.add((package, key))
                done.add((deployment_id, package))
                ecosystem, name = package.split("/", 1)
                upgrades.append({"deployment_id": deployment_id, "ecosystem": ecosystem,
                                 "package": name, "version": version})
                break
    return upgrades
