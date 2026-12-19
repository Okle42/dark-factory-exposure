"""Which upgrades go on a day's plan (spec §10, §1 rules 3 and 4, stage 2 "Plans").

Candidates are the (deployment, package) pairs of deployments in today's windows and not
frozen today that have an open exposure some released, unyanked, newer version closes. For
each candidate and each such version, its *value* is today's weight of the open exposures the
version closes minus the weight of known advisories it would newly expose the deployment to.

Slots: every `plain` upgrade takes one; the upgrades of one package of another ecosystem to
the same version take one together. Each slot is spent, greedily, on the option of most total
value still open:
  - a `plain` candidate's best version (one deployment), or
  - one version of a shared package, taken by every still-unplanned candidate of that package
    to which it is worth something (the newest version wins a tie).
Then every remaining candidate of a shared package rides free on the best version already
paid for that closes something for it, and while slots remain every other candidate takes its
own best version. A plan is therefore short of `slots` only when every candidate is on it
(rule 4). Every target closes an open exposure and is named as it was released. Upgrades
are listed by their value to the deployment, most valuable first, then deployment, package.
"""
from __future__ import annotations

import heapq

from rules import inside, parse


def coverage(state, package: str) -> list[tuple]:
    """(key, version as released, advisories containing it) for each unyanked release of
    `package`, oldest first; cached until the package gets a release, an advisory or a yank."""
    versions = state.sorted_releases.get(package, [])
    advisories = state.by_package.get(package, [])
    yanked = state.yanked.get(package, ())
    stamp = (len(versions), len(advisories), len(yanked))
    cached = state.coverage_cache.get(package)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    table = [(key, v, frozenset(a for a in advisories if inside(key, state.ranges[a])))
             for key, v in versions if key not in yanked]
    state.coverage_cache[package] = (stamp, table)
    return table


def new_weight(state, deployment_id: str, advisory_id: str) -> int:
    """The weight a newly opened exposure would have (never overdue on its first day)."""
    adv = state.advisories[advisory_id]
    return state.deployments[deployment_id]["criticality"] * adv["severity"] * \
        (10 if adv["exploited_day"] is not None else 1)


def candidates(state, day: int) -> dict:
    """{(deployment, package): {version key: (value, version as released)}}."""
    out = {}
    for deployment_id, held in state.exposures.items():
        row = state.deployments[deployment_id]
        if not held or day % 7 not in row["windows"] or state.frozen(deployment_id, day):
            continue
        by_package: dict[str, dict] = {}
        for advisory_id, (package, _, _) in held.items():
            by_package.setdefault(package, {})[advisory_id] = \
                state.weight(deployment_id, advisory_id, day)
        for package, weights in by_package.items():
            at = parse(package.split("/", 1)[0], row["packages"][package])
            open_ids = set(weights)
            options = {}
            for key, version, containing in coverage(state, package):
                if not at < key:
                    continue
                closed = open_ids - containing
                if closed:
                    options[key] = (sum(weights[a] for a in closed) -
                                    sum(new_weight(state, deployment_id, a)
                                        for a in containing - open_ids), version)
            if options:
                out[(deployment_id, package)] = options
    return out


def best(options: dict) -> tuple:
    """(value, key, version) of the most valuable option, the newest on a tie."""
    found = None
    for key, (value, version) in options.items():
        if found is None or value > found[0] or (value == found[0] and found[1] < key):
            found = (value, key, version)
    return found


def plan(state, day: int, slots: int) -> list[dict]:
    """The upgrades of the plan for `day` with `slots` (see the module docstring)."""
    values = candidates(state, day)
    members: dict[str, list] = {}
    for deployment_id, package in values:
        members.setdefault(package, []).append(deployment_id)
    assigned: dict[tuple, tuple] = {}          # (deployment, package) -> (value, version)
    paid: dict[str, set] = {}                  # shared package -> version keys paid for

    def worth(package: str, key) -> int:
        total = 0
        for deployment_id in members[package]:
            if (deployment_id, package) not in assigned:
                got = values[(deployment_id, package)].get(key)
                if got is not None and got[0] > 0:
                    total += got[0]
        return total

    # heap rows: (-value, kind, tie, package, key, version); kind 0 plain, 1 shared
    heap = []
    for (deployment_id, package), options in values.items():
        if package.startswith("plain/"):
            value, key, version = best(options)
            heap.append((-value, 0, deployment_id, package, key, version))
    for package, deployments in members.items():
        if package.startswith("plain/"):
            continue
        offered = {}
        for deployment_id in deployments:
            for key, (_, version) in values[(deployment_id, package)].items():
                offered[key] = version
        for rank, key in enumerate(sorted(offered)):
            heap.append((-worth(package, key), 1, -rank, package, key, offered[key]))
    heapq.heapify(heap)

    used = 0
    while heap and used < slots:
        negative, kind, tie, package, key, version = heapq.heappop(heap)
        if kind == 0:
            assigned[(tie, package)] = (-negative, version)
            used += 1
            continue
        now = worth(package, key)
        if now <= 0:
            continue
        if now != -negative:                    # members were taken since it was valued
            heapq.heappush(heap, (-now, 1, tie, package, key, version))
            continue
        paid.setdefault(package, set()).add(key)
        used += 1
        for deployment_id in members[package]:
            got = values[(deployment_id, package)].get(key)
            if (deployment_id, package) not in assigned and got is not None and got[0] > 0:
                assigned[(deployment_id, package)] = (got[0], version)

    rest = sorted((-best(options)[0], deployment_id, package)
                  for (deployment_id, package), options in values.items()
                  if (deployment_id, package) not in assigned)
    for _, deployment_id, package in rest:
        options = values[(deployment_id, package)]
        shared = not package.startswith("plain/")
        free = [(options[k][0], k) for k in paid.get(package, ()) if k in options] \
            if shared else []
        if free:
            assigned[(deployment_id, package)] = options[max(free)[1]]
        elif used < slots:
            _, key, version = best(options)
            used += 1
            if shared:
                paid.setdefault(package, set()).add(key)
            assigned[(deployment_id, package)] = (options[key][0], version)
    chosen = sorted((-value, d, p, v) for (d, p), (value, v) in assigned.items())
    return [{"deployment_id": d, "ecosystem": p.split("/", 1)[0], "package": p.split("/", 1)[1],
             "version": v} for _, d, p, v in chosen]
