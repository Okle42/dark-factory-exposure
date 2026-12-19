"""Which upgrades go on a day's plan: the stage-3 starting policy ("A starting policy").

The list: each open exposure on a deployment in today's windows and not frozen today which
some released, unyanked version newer than the running one would close, ranked by weight on
the plan's day (highest first), then deployment id, then advisory id. Plans change nothing,
so the list is built once.

A walk takes the list in order. An exposure whose deployment and package already have an
upgrade is passed over. Otherwise the upgrade added moves the package to the oldest closing
version that rule 3 allows: slots counted as in stage 2 ("Plans") stay within `slots`, and
after all of the deployment's upgrades in the plan, every requirement of or on an upgraded
package holds (a requirement on a package the deployment does not run never holds). When a
walk adds an upgrade, the list is walked again from its top; when it adds nothing, the first exposure on
the list that a rule-3 set of upgrades of its deployment would close gets such a set with
the fewest upgrades, and the walks start again. It stops when there is none.

Ties the text leaves open (T1-T5, sent to the Checker): the fewest set is the first found by
iterative deepening on its size; a branch starts from the exposure's package at each closing
version, oldest first, and mends the first broken requirement (packages in package order,
each release's requirements as listed) by moving the required package to a version inside
the range, oldest first, or else the requiring package to a newer version, oldest first; a
package already moved is not moved again. Upgrades are listed in the order they were added,
each naming the release as it was released.

Cost. Re-walks are exact but incremental: an exposure a walk passed over can only become
addable once its deployment moves a package its own is tied to by a requirement, so only
those exposures are looked at again (see `changed`), lowest position first. The set search is a branch-and-bound depth-first search
that returns the same set as the iterative deepening above; a branch dies as soon as a
requirement between two packages that can no longer move is broken. Searches that found no
set are remembered until the deployment's part of the plan changes. Every requirement the
planner evaluates counts against WORK; a plan that reaches it stops adding and keeps what it
has, so a plan's time stays bounded whatever the requirements look like.
"""
from __future__ import annotations

import bisect
import heapq

from rules import parse

WORK = 300_000          # requirement evaluations per plan (see "Cost" above)


class OutOfWork(Exception):
    """The plan reached WORK."""


def holds(v, low, high) -> bool:
    return v is not None and (low is None or not v < low) and (high is None or v < high)


class Day:  # pylint: disable=too-many-instance-attributes
    """One plan being built."""

    def __init__(self, state, day: int, slots: int):
        self.state, self.day, self.slots = state, day, slots
        self.used = 0
        self.work = 0
        self.groups: set = set()               # (package, key) of shared slots taken
        self.group_keys: dict[str, set] = {}   # package -> keys of its shared slots
        self.moved: dict[str, dict] = {}       # deployment -> {package: key}
        self.upgrades: list[dict] = []
        self.running: dict[str, dict] = {}     # deployment -> {package: key}
        self.users: dict[str, dict] = {}       # deployment -> {package: [(user, low, high)]}
        self.newer_cache: dict = {}

    def spend(self, n: int) -> None:
        self.work += n
        if self.work > WORK:
            raise OutOfWork

    # -- what the deployment runs, and requirements --
    def needs(self, package: str, key) -> list:
        """[(required package, low, high)] of the release of `package` at `key`."""
        return [(dep, low, high) for dep, (low, high) in
                self.state.requires.get(package, {}).get(key, ())]

    def runs(self, deployment_id: str) -> dict:
        found = self.running.get(deployment_id)
        if found is None:
            packages = self.state.deployments[deployment_id]["packages"]
            found = {p: parse(p.split("/", 1)[0], v) for p, v in packages.items()}
            users: dict[str, list] = {}
            for p in sorted(found):
                for dep, low, high in self.needs(p, found[p]):
                    users.setdefault(dep, []).append((p, low, high))
            self.running[deployment_id], self.users[deployment_id] = found, users
        return found

    def newer(self, package: str, at) -> list:
        """(key, version as released) of the unyanked releases newer than `at`, oldest first."""
        found = self.newer_cache.get((package, at))
        if found is None:
            yanked = self.state.yanked.get(package, ())
            found = [(k, v) for k, v in self.state.sorted_releases.get(package, ())
                     if at < k and k not in yanked]
            self.newer_cache[(package, at)] = found
        return found

    def broken(self, deployment_id: str, moves: dict, fixed):
        """The first requirement of or on a moved package that does not hold once `moves`
        ({package: key}, the deployment's planned moves included) are carried out, as
        (requiring package, required package, low, high), or None; "dead" when a broken one
        joins two packages for which `fixed` is true (no move can mend it)."""
        running = self.runs(deployment_id)
        users = self.users[deployment_id]
        look = set(moves)
        for p in moves:
            look.update(u for u, _, _ in users.get(p, ()))
        first = None
        for p in sorted(look):
            reqs = self.needs(p, moves[p]) if p in moves else \
                [r for r in self.needs(p, running[p]) if r[0] in moves]
            self.spend(len(reqs) + 1)
            for dep, low, high in reqs:
                there = moves.get(dep, running.get(dep))
                if not holds(there, low, high):
                    if fixed(p) and (dep not in running or fixed(dep)):
                        return "dead"
                    if first is None:
                        first = (p, dep, low, high)
        return first

    def cost(self, package: str, key, extra) -> int:
        """Slots `package` moving to `key` adds, given the plan and `extra` groups."""
        if package.startswith("plain/"):
            return 1
        return 0 if (package, key) in self.groups or (package, key) in extra else 1

    # -- adding --
    def add(self, deployment_id: str, package: str, key, version: str) -> None:
        if package.startswith("plain/"):
            self.used += 1
        elif (package, key) not in self.groups:
            self.groups.add((package, key))
            self.group_keys.setdefault(package, set()).add(key)
            self.used += 1
        self.moved.setdefault(deployment_id, {})[package] = key
        ecosystem, name = package.split("/", 1)
        self.upgrades.append({"deployment_id": deployment_id, "ecosystem": ecosystem,
                              "package": name, "version": version})

    def single(self, deployment_id: str, package: str, closing: list):
        """The oldest of `closing` (sorted, oldest first) that rule 3 lets join the plan."""
        running = self.runs(deployment_id)
        planned = self.moved.get(deployment_id, {})
        low = high = None                      # what the packages requiring it accept
        for user, ulow, uhigh in self.users[deployment_id].get(package, ()):
            if user in planned:
                continue
            if ulow is not None and (low is None or low < ulow):
                low = ulow
            if uhigh is not None and (high is None or uhigh < high):
                high = uhigh
        for user, key in planned.items():
            for dep, ulow, uhigh in self.needs(user, key):
                if dep == package:
                    if ulow is not None and (low is None or low < ulow):
                        low = ulow
                    if uhigh is not None and (high is None or uhigh < high):
                        high = uhigh
        start = 0 if low is None else bisect.bisect_left([k for k, _ in closing], low)
        for key, version in closing[start:]:
            if high is not None and not key < high:
                break
            if self.used + self.cost(package, key, ()) > self.slots:
                continue
            reqs = self.needs(package, key)
            self.spend(len(reqs) + 1)
            if all(holds(planned.get(dep, running.get(dep)), rlow, rhigh)
                   for dep, rlow, rhigh in reqs):
                return key, version
        return None

    def fewest(self, deployment_id: str, package: str, closing: list):
        """The fewest-upgrade rule-3 set moving `package` to one of `closing` (T4), as
        [(package, key, version)], or None."""
        if self.used >= self.slots:            # only shared slots already taken are free
            taken = self.group_keys.get(package)
            if package.startswith("plain/") or not taken or \
                    not any(k in taken for k, _ in closing):
                return None
        planned = self.moved.get(deployment_id, {})
        running = self.runs(deployment_id)
        names: dict = {}
        best: list = [None]                    # [(size, [(package, key)])]
        failed: dict = {}                      # frozenset(chosen) -> most room it failed with

        def options(p: str, low=None, high=None, wanted=False) -> list:
            if p in planned or p not in running:
                return []
            return [(k, v) for k, v in self.newer(p, running[p])
                    if not wanted or holds(k, low, high)]

        def search(chosen: dict, groups: frozenset, used: int):
            limit = None if best[0] is None else best[0][0] - 1 - len(chosen)
            if limit is not None and limit < 0:
                return
            seal = frozenset(chosen.items())
            room = 10 ** 6 if limit is None else limit
            if failed.get(seal, -1) >= room:
                return
            moves = {**planned, **chosen}
            problem = self.broken(deployment_id, moves,
                                  lambda p: p in moves or p not in running)
            if problem == "dead":
                failed[seal] = 10 ** 6
                return
            if problem is None:
                if best[0] is None or len(chosen) < best[0][0]:
                    best[0] = (len(chosen), list(chosen.items()))
                return
            if limit == 0:
                return
            holder, dep, low, high = problem
            tries = [] if dep in chosen else \
                [(dep, kv) for kv in options(dep, low, high, wanted=True)]
            if holder not in chosen:
                tries += [(holder, kv) for kv in options(holder)]
            for p, (k, v) in tries:
                add = self.cost(p, k, groups)
                if used + add > self.slots:
                    continue
                names[(p, k)] = v
                search({**chosen, p: k}, groups | ({(p, k)} if add and
                       not p.startswith("plain/") else frozenset()), used + add)
            room_now = None if best[0] is None else best[0][0] - 1 - len(chosen)
            failed[seal] = max(failed.get(seal, -1), 10 ** 6 if room_now is None else room)

        for key, version in closing:
            add = self.cost(package, key, ())
            if self.used + add > self.slots:
                continue
            names[(package, key)] = version
            groups = frozenset({(package, key)}) if add and not package.startswith("plain/") \
                else frozenset()
            search({package: key}, groups, self.used + add)
            if best[0] is not None and best[0][0] == 1:
                break
        if best[0] is None:
            return None
        moves = best[0][1]                     # the exposure's package first, then as found
        return [(p, k, names[(p, k)]) for p, k in moves]


def plan(state, day: int, slots: int) -> list[dict]:
    """The upgrades of the plan for `day` with `slots` (see the module docstring)."""
    ranked = []
    outside: dict = {}                         # advisory -> ([keys], [(key, version)])
    for deployment_id, held in state.exposures.items():
        if not held or day % 7 not in state.deployments[deployment_id]["windows"] or \
                state.frozen(deployment_id, day):
            continue
        for advisory_id, (package, running, _) in held.items():
            found = outside.get(advisory_id)
            if found is None:
                ranges = state.ranges[advisory_id]
                yanked = state.yanked.get(package, ())
                rows = [(k, v) for k, v in state.sorted_releases.get(package, ())
                        if k not in yanked and not any(holds(k, low, high)
                                                       for low, high in ranges)]
                found = outside[advisory_id] = ([k for k, _ in rows], rows)
            at = parse(package.split("/", 1)[0], running)
            closing = found[1][bisect.bisect_right(found[0], at):]
            if closing:
                ranked.append((-state.weight(deployment_id, advisory_id, day), deployment_id,
                               advisory_id, package, closing))
    ranked.sort(key=lambda row: row[:3])
    build = Day(state, day, slots)
    try:
        run(build, ranked)
    except OutOfWork:
        pass
    return build.upgrades


def run(build: Day, ranked: list) -> None:  # pylint: disable=too-many-locals
    """The walks and set steps of the policy over `ranked`."""
    by_pair: dict[tuple, list] = {}            # (deployment, package) -> positions
    by_deployment: dict[str, list] = {}
    for i, row in enumerate(ranked):
        by_pair.setdefault((row[1], row[3]), []).append(i)
        by_deployment.setdefault(row[1], []).append(i)
    seals = [(d, p, tuple(k for k, _ in closing)) for _, d, _, p, closing in ranked]
    wanted_by: dict[str, set] = {}             # package -> packages some release requires it of
    for package, releases in build.state.requires.items():
        for reqs in releases.values():
            for dep, _ in reqs:
                wanted_by.setdefault(dep, set()).add(package)
    done: set = set()                          # (deployment, package) upgraded
    pending = list(range(len(ranked)))         # heap of positions a walk must look at
    queued = set(pending)
    touch: dict[str, int] = {}                 # deployment -> changes that may enable a set
    no_set: dict = {}                          # (deployment, package, closing) -> touch
    set_pending = list(range(len(ranked)))     # heap of positions the set step must look at
    set_queued = set(set_pending)

    def changed(deployment_id: str, package: str, key) -> None:
        """Mark what moving `package` to `key` on `deployment_id` may have made addable.
        A passed-over exposure of that deployment can only become addable when its package
        is tied to the moved one by a requirement: one the moved package had or now has, or
        one some release of its own package has on it. A new shared slot never makes one
        addable: it is only taken while slots remain, and it saves no more than it uses."""
        touch[deployment_id] = touch.get(deployment_id, 0) + 1
        for i in by_deployment.get(deployment_id, ()):
            if i not in set_queued:
                set_queued.add(i)
                heapq.heappush(set_pending, i)
        running = build.runs(deployment_id)
        tied = set(wanted_by.get(package, ()))
        tied.update(dep for dep, _, _ in build.needs(package, running[package]))
        tied.update(dep for dep, _, _ in build.needs(package, key))
        for other in tied:
            if (deployment_id, other) in done:
                continue
            for i in by_pair.get((deployment_id, other), ()):
                if i not in queued:
                    queued.add(i)
                    heapq.heappush(pending, i)

    while True:
        while pending:                         # walks: the first addable exposure, again
            i = heapq.heappop(pending)
            queued.discard(i)
            _, deployment_id, _, package, closing = ranked[i]
            if (deployment_id, package) in done:
                continue
            found = build.single(deployment_id, package, closing)
            if found is None:
                continue
            key, version = found
            build.add(deployment_id, package, key, version)
            done.add((deployment_id, package))
            changed(deployment_id, package, key)
        while set_pending:                     # set step: the first exposure with a set
            i = heapq.heappop(set_pending)
            set_queued.discard(i)
            _, deployment_id, _, package, closing = ranked[i]
            if (deployment_id, package) in done:
                continue
            seal = seals[i]
            if no_set.get(seal) == touch.get(deployment_id, 0):
                continue
            found = build.fewest(deployment_id, package, closing)
            if found is None:
                no_set[seal] = touch.get(deployment_id, 0)
                continue
            for p, key, version in found:
                build.add(deployment_id, p, key, version)
                done.add((deployment_id, p))
                changed(deployment_id, p, key)
            break
        else:
            return
