"""Which upgrades go on a day's plan (spec §10, §1 rules 3 and 4)."""
from __future__ import annotations


def starting_policy(state, day: int, slots: int) -> list[dict]:
    """Spec §14: rank closable open exposures on deployments in today's windows by weight
    (ties: deployment id, then advisory id); give each (deployment, package) not yet on the
    plan the oldest newer release outside the advisory's ranges, until `slots` are used."""
    ranked = []
    for deployment_id, held in state.exposures.items():
        if day % 7 not in state.deployments[deployment_id]["windows"]:
            continue
        for advisory_id in held:
            closers = state.closers(deployment_id, advisory_id)
            if closers:
                ranked.append((-state.weight(deployment_id, advisory_id, day), deployment_id,
                               advisory_id, held[advisory_id][0], closers[0]))
    ranked.sort()
    upgrades, done = [], set()
    for _, deployment_id, _, package, target in ranked:
        if len(upgrades) >= slots:
            break
        if (deployment_id, package) in done:
            continue
        done.add((deployment_id, package))
        upgrades.append({"deployment_id": deployment_id, "package": package, "version": target})
    return upgrades


plan = starting_policy
