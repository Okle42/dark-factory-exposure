"""Which upgrades go on a day's plan (stage 4: stage 3's "Plans" and rules 3 and 4, accepted
exposures left off, as "A starting policy" of stage 4 does).

Stage 4 changes to the stage-3 choice by value (WI-14): an exposure is valued by what leaving
it open costs until its deployment's next window (x5 once past its fix-by day), not by
today's weight alone; a team whose two or more upgrades of the last two days show in no scan
is taken not to carry out plans now, and its deployments are left to the policy's walks; an
upgrade made by a plan of the last 14 days that no later scan shows may have been carried out
and reported late (a scan may come 14 days late), so moving it again keeps UNSEEN % of its
value.

First, a choice by value (stage 2's choice, held to rule 3; see `choose`). Each (deployment,
package) with an open exposure on a deployment in today's windows and not frozen today is
valued per newer version: today's weight of the open exposures it closes, less what known
advisories would newly weigh there. Slots go, greedily, to the option of most value still
open: a `plain` package's best version for one deployment, or one version of a shared
package for every deployment it is worth something to (one slot for all of them). A move
that requirements stop on its own comes with the fewest set of upgrades that lets it hold,
when that set's slots fit. Then every deployment of a shared package rides free on a version
already paid for that it can take.

Then the starting policy runs on what is left, so rule 4 holds: the list of open exposures,
ranked by weight on the plan's day (highest first), then deployment id, then advisory id; a
walk adds, for each exposure whose deployment and package have no upgrade yet, the oldest
closing version that rule 3 allows within `slots` (a requirement on a package the
deployment does not run never holds); when a walk adds an upgrade the list is walked again
from its top; when it adds nothing, the first exposure on the list that a rule-3 set of
upgrades of its deployment would close gets such a set with the fewest upgrades, and the
walks start again. It stops when there is none.

Ties the text leaves open (T1-T5, sent to the Checker): the fewest set is the first found by
iterative deepening on its size; a branch starts from the exposure's package at each closing
version, oldest first, and mends the first broken requirement (packages in package order,
each release's requirements as listed) by moving the required package to a version inside
the range, oldest first, or else the requiring package to a newer version, oldest first; a
package already moved is not moved again. Upgrades are listed in the order they were added,
each naming the release as it was released.

Cost. Re-walks are exact but incremental: an exposure a walk passed over can only become
addable once its deployment moves a package its own is tied to by a requirement, so only
those exposures are looked at again (see `changed`), lowest position first. The set search is a
branch-and-bound depth-first search that returns the same set as the iterative deepening
above. It cuts only branches that cannot hold a set (fewer) than the best found: a requirement
broken between two packages that can no longer move; a package that must move (a broken
requirement ties it to one that cannot) for which no slot or no size is left; a package no
set can move at all (`frozen`); a package whose requiring packages would need more slots than
are left (`pinned`). Searches that found no set are remembered until the deployment's part
of the plan changes.

The choice by value may take CHOOSE requirement evaluations, valuing pairs from the heaviest
exposure down; past it the policy's walks finish the plan. Budgets bound a plan's time without
stopping the plan. One fewest-set search may evaluate EXACT
requirements, and all of a plan's EXACT_POOL; a search that reaches its budget takes the
best set it has found, or else the first set a depth-first search finds within ANY. Only a
deployment whose every set lies beyond ANY evaluations can be left without one.
"""
from __future__ import annotations

import bisect
import heapq

from rules import fix_by, parse

UNSEEN = 58             # % of an upgrade's value kept while the plan that made it is unseen


def stalled(state, day: int) -> set:
    """Teams whose upgrades planned in the last two days (two or more) were none carried out:
    the scans since show none of them, so the team is likely not carrying out plans now."""
    planned: dict = {}
    for back in (1, 2):
        plan_ = state.plans.get(day - back)
        if plan_ is None:
            continue
        for u in plan_["upgrades"]:
            row = state.deployments[u["deployment_id"]]
            package = f"{u['ecosystem']}/{u['package']}"
            running = row["packages"].get(package)
            done = running is not None and \
                parse(u["ecosystem"], running) >= parse(u["ecosystem"], u["version"])
            seen = planned.setdefault(row["team_id"], [0, 0])
            seen[0] += 1
            seen[1] += done
    return {team for team, (n, done) in planned.items() if n >= 2 and not done}


def unseen(state, day: int) -> set:
    """(deployment, package) upgraded by a plan of the last 14 days with no scan of the
    deployment dated after that plan: carried out and reported late, or failed."""
    found = set()
    for back in range(1, 15):
        plan_ = state.plans.get(day - back)
        if plan_ is None:
            continue
        for u in plan_["upgrades"]:
            last = state.deployments[u["deployment_id"]]["last_scan_day"]
            if last is None or last <= day - back:
                found.add((u["deployment_id"], f"{u['ecosystem']}/{u['package']}"))
    return found


def gap(state, deployment_id: str, day: int) -> int:
    """Days from `day` to the deployment's next window day on which it is not frozen."""
    windows = state.deployments[deployment_id]["windows"]
    for t in range(1, 60):
        if (day + t) % 7 in windows and not state.frozen(deployment_id, day + t):
            return t
    return 60


def ahead(state, deployment_id: str, advisory_id: str, day: int) -> int:
    """What leaving the exposure open costs: its weight summed over the days until the
    deployment's next window, x5 from the day after its fix-by day."""
    horizon = gap(state, deployment_id, day)
    w = state.weight(deployment_id, advisory_id, day)
    if w == 0:
        return 0
    opened = state.exposures[deployment_id][advisory_id][2]
    due = fix_by(opened, state.severity_on(advisory_id, day))
    if day > due:
        return w * horizon
    late = max(0, day + horizon - 1 - due)
    return w * (horizon - late) + 5 * w * late


EXACT = 20_000          # requirement evaluations one fewest-set search may take
EXACT_POOL = 200_000    # ... all the fewest-set searches of one plan may take together
ANY = 5_000             # ... one search for any set may take (see "Cost" above)
CHOOSE = 60_000         # ... the choice by value may take, before the policy's walks finish


class OutOfWork(Exception):
    """A search reached its budget."""


def holds(v, low, high) -> bool:
    return v is not None and (low is None or not v < low) and (high is None or v < high)


def breaking(lows: list, highs: list, key) -> int:
    """How many of the ranges whose sorted lows and highs these are `key` is outside."""
    return len(lows) - bisect.bisect_right(lows, key) + bisect.bisect_right(highs, key)


class Day:  # pylint: disable=too-many-instance-attributes
    """One plan being built."""

    def __init__(self, state, day: int, slots: int):
        self.state, self.day, self.slots = state, day, slots
        self.used = 0
        self.work = 0
        self.stop = float("inf")               # work at which the running search gives up
        self.exact_spent = 0
        self.groups: set = set()               # (package, key) of shared slots taken
        self.group_keys: dict[str, set] = {}   # package -> keys of its shared slots
        self.moved: dict[str, dict] = {}       # deployment -> {package: key}
        self.upgrades: list[dict] = []
        self.running: dict[str, dict] = {}     # deployment -> {package: key}
        self.users: dict[str, dict] = {}       # deployment -> {package: [(user, low, high)]}
        self.newer_cache: dict = {}
        self.no_start: dict = {}               # (deployment, package, key) -> planned moves
        self.pinned_cache: dict = {}
        self.breaks_cache: dict = {}
        self.frozen_cache: dict = {}           # (deployment, planned moves) -> {package: bool}

    def spend(self, n: int) -> None:
        self.work += n
        if self.work > self.stop:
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

    def broken(self, deployment_id: str, moves: dict, fresh: dict,
               planned_users: dict) -> list:
        """Every requirement of or on a moved package that does not hold once `moves`
        ({package: key}, the deployment's planned moves included) are carried out, as
        [(requiring package, required package, low, high)]. The planned moves already hold
        every requirement among themselves and with what runs (rule 3), so only requirements
        of or on `fresh`, the moves beyond them, can break; `planned_users` maps a package to
        the planned packages whose new release requires it."""
        running = self.runs(deployment_id)
        users = self.users[deployment_id]
        look = set(fresh)
        for p in fresh:
            look.update(u for u, _, _ in users.get(p, ()))
            look.update(planned_users.get(p, ()))
        found = []
        for p in look:
            if p in fresh:
                reqs = self.needs(p, moves[p])
            else:
                reqs = [r for r in self.needs(p, moves.get(p, running[p])) if r[0] in fresh]
            self.spend(len(reqs) + 1)
            found += [(p, dep, low, high) for dep, low, high in reqs
                      if not holds(moves.get(dep, running.get(dep)), low, high)]
        return found

    def bounds(self, users: list) -> tuple:
        """The sorted lows and highs of what `users` [(user, low, high)] accept: a version
        below a low or at a high breaks one requirement each."""
        self.spend(len(users) + 1)
        return (sorted(low for _, low, _ in users if low is not None),
                sorted(high for _, _, high in users if high is not None))

    def breaks(self, deployment_id: str, package: str) -> tuple:
        """`bounds` of the requirements on `package` of the deployment's packages that run
        their running release, for `breaking`."""
        planned = self.moved.get(deployment_id, {})
        seal = (deployment_id, package, len(planned))
        found = self.breaks_cache.get(seal)
        if found is None:
            found = self.breaks_cache[seal] = self.bounds(
                [r for r in self.users[deployment_id].get(package, ()) if r[0] not in planned])
        return found

    def pinned(self, deployment_id: str, package: str) -> int:
        """The fewest slots a set moving `package` needs for the packages that require it:
        over its newer versions, the fewest requiring packages a version breaks a
        requirement of, counting only those that cannot share a slot already taken. Each of
        them has to move too, as `package` cannot go back."""
        planned = self.moved.get(deployment_id, {})
        seal = (deployment_id, package, len(planned), len(self.groups))
        found = self.pinned_cache.get(seal)
        if found is None:
            users = [(u, low, high) for u, low, high in self.users[deployment_id].get(package, ())
                     if u not in planned and (u.startswith("plain/") or u not in self.group_keys)]
            found = 0
            if users:
                running = self.runs(deployment_id)
                lows, highs = self.bounds(users)
                keys = [k for k, _ in self.newer(package, running[package])]
                # the count only drops where a low is reached: the fewest is at the oldest
                # version or at the oldest version reaching some low
                found = min((breaking(lows, highs, keys[i]) for i in
                             {0, *(bisect.bisect_left(keys, low) for low in lows)}
                             if i < len(keys)), default=0)
            self.pinned_cache[seal] = found
        return found

    def frozen(self, deployment_id: str, package: str) -> bool:
        """True when no rule-3 set of the deployment can move `package`: every newer
        version of it requires something the deployment does not run, or a version a planned
        or frozen package is not at. (A package still being decided counts as movable.)"""
        planned = self.moved.get(deployment_id, {})
        known = self.frozen_cache.get((deployment_id, len(planned)))
        if known is None:
            known = self.frozen_cache[(deployment_id, len(planned))] = {}
        found = known.get(package)
        if found is None:
            known[package] = False             # while deciding: movable, which is safe
            running = self.runs(deployment_id)
            found = package not in planned and package in running
            if found:
                releases = self.state.requires.get(package, {})
                for key, _ in self.newer(package, running[package]):
                    reqs = releases.get(key, ())
                    self.spend(len(reqs) + 1)
                    for dep, (low, high) in reqs:
                        if dep not in running:
                            break
                        stays = known.get(dep)
                        if stays is None:
                            stays = self.frozen(deployment_id, dep)
                        if (stays or dep in planned) and \
                                not holds(planned.get(dep, running[dep]), low, high):
                            break
                    else:
                        found = False          # this version can move, as far as we know
                        break
            known[package] = found
        return found

    def stuck(self, deployment_id: str, package: str) -> bool:
        """True when no rule-3 set moving `package` fits, whatever version it closes with:
        it cannot move, or the packages requiring it need more slots than are left. Taking
        more slots never undoes this (a shared slot saves no more than it takes)."""
        first = 1 if package.startswith("plain/") or package not in self.group_keys else 0
        return self.used + first + self.pinned(deployment_id, package) > self.slots or \
            self.frozen(deployment_id, package)

    def allows(self, deployment_id: str, package: str, key) -> bool:
        """Whether rule 3 lets `package` move to `key` alone, with the deployment's plan."""
        running = self.runs(deployment_id)
        planned = self.moved.get(deployment_id, {})
        if package in planned:
            return False
        reqs = self.needs(package, key)
        self.spend(len(reqs) + 1)
        for dep, low, high in reqs:
            if not holds(planned.get(dep, running.get(dep)), low, high):
                return False
        for user, low, high in self.users[deployment_id].get(package, ()):
            if user not in planned and not holds(key, low, high):
                return False
        for user, at in planned.items():
            for dep, low, high in self.needs(user, at):
                if dep == package and not holds(key, low, high):
                    return False
        return True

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
        """A rule-3 set moving `package` to one of `closing`, as [(package, key, version)],
        or None. Within EXACT (and EXACT_POOL) it is the fewest-upgrade set of T4; a search
        that reaches its budget takes the best set it found, else any set a depth-first search
        finds first within ANY."""
        if self.used >= self.slots:            # only shared slots already taken are free
            taken = self.group_keys.get(package)
            if package.startswith("plain/") or not taken or \
                    not any(k in taken for k, _ in closing):
                return None
        if self.stuck(deployment_id, package):
            return None
        if self.exact_spent < EXACT_POOL:
            start = self.work
            self.stop = start + min(EXACT, EXACT_POOL - self.exact_spent)
            best: list = [None]
            try:
                return self.search_sets(deployment_id, package, closing, best, True)
            except OutOfWork:
                if best[0] is not None:
                    return best[0][1]
            finally:
                self.exact_spent += self.work - start
                self.stop = float("inf")
        self.stop = self.work + ANY
        try:
            return self.search_sets(deployment_id, package, closing, [None], False)
        except OutOfWork:
            return None
        finally:
            self.stop = float("inf")

    def search_sets(self, deployment_id: str, package: str, closing: list, best: list,
                    exact: bool):  # pylint: disable=too-many-arguments,too-many-locals
        """With `exact`, the fewest set of T4; without, the first set found. `best[0]` holds
        (size, [(package, key, version)]) of the best set found so far."""
        planned = self.moved.get(deployment_id, {})
        running = self.runs(deployment_id)
        planned_users: dict = {}
        for p, key in planned.items():
            for dep, _, _ in self.needs(p, key):
                planned_users.setdefault(dep, []).append(p)
        names: dict = {}
        failed: dict = {}                      # frozenset(chosen) -> most room it failed with

        def options(p: str, low=None, high=None, wanted=False) -> list:
            if p in planned or p not in running or self.frozen(deployment_id, p):
                return []
            return [(k, v) for k, v in self.newer(p, running[p])
                    if not wanted or holds(k, low, high)]

        users = self.users[deployment_id]

        self.frozen(deployment_id, package)
        known = self.frozen_cache[(deployment_id, len(planned))]   # package -> frozen

        def fixed(p: str, moves: dict) -> bool:
            stays = known.get(p)
            if stays is None:
                stays = self.frozen(deployment_id, p)
            return stays or p in moves or p not in running

        def grow(edges: list, p: str, key, moves: dict, chosen: dict):
            """`edges` (the broken requirements) once `p`, already in `moves`, moves to `key`;
            None when one of them joins two packages that cannot move (a dead branch). Only
            requirements of or on `p` change."""
            reqs = self.needs(p, key)
            mine = users.get(p, ())
            self.spend(len(reqs) + len(mine) + 1)
            found = [e for e in edges if e[0] != p and e[1] != p]
            for d, rlow, rhigh in reqs:
                if not holds(moves.get(d, running.get(d)), rlow, rhigh):
                    if d in moves or d not in running or self.frozen(deployment_id, d):
                        return None
                    found.append((p, d, rlow, rhigh))
            for user, rlow, rhigh in mine:
                if user not in moves and not holds(key, rlow, rhigh):
                    if self.frozen(deployment_id, user):
                        return None
                    found.append((user, p, rlow, rhigh))
            for user in [*chosen, *planned_users.get(p, ())]:
                if user != p:
                    for d, rlow, rhigh in self.needs(user, moves[user]):
                        if d == p and not holds(key, rlow, rhigh):
                            return None
            return found

        def first(edges: list, moves: dict):
            """The first broken requirement: packages in package order, each release's
            requirements as listed."""
            holder = min(e[0] for e in edges)
            mine = {e[1:] for e in edges if e[0] == holder}
            for req in self.needs(holder, moves.get(holder, running[holder])):
                if req in mine:
                    return (holder, *req)
            raise AssertionError("a broken requirement is not listed")

        def search(chosen: dict, groups: frozenset, used: int, edges: list):
            limit = None if best[0] is None else best[0][0] - 1 - len(chosen)
            if limit is not None and limit < 0:
                return
            seal = frozenset(chosen.items())
            room = 10 ** 6 if limit is None else limit
            if failed.get(seal, -1) >= room:
                return
            moves = {**planned, **chosen}
            forced: set = set()
            stuck = {p: fixed(p, moves) for p in {p for e in edges for p in e[:2]}}
            for holder, dep, _, _ in edges:
                if stuck[holder]:
                    if stuck[dep]:
                        failed[seal] = 10 ** 6
                        return
                    forced.add(dep)
                elif stuck[dep]:
                    forced.add(holder)
            sharing = {g[0] for g in groups}
            if used + sum(                     # each forced package still needs a move
                    1 for p in forced if p.startswith("plain/") or not
                    (p in self.group_keys or p in sharing)) > self.slots:
                failed[seal] = 10 ** 6
                return
            if limit is not None and len(forced) > limit:
                failed[seal] = max(failed.get(seal, -1), room)
                return
            if not edges:
                if best[0] is None or len(chosen) < best[0][0]:
                    best[0] = (len(chosen), [(p, k, names[(p, k)]) for p, k in chosen.items()])
                return
            if limit == 0:
                return
            holder, dep, low, high = first(edges, moves)
            tries = [] if dep in chosen else \
                [(dep, kv) for kv in options(dep, low, high, wanted=True)]
            if holder not in chosen:
                tries += [(holder, kv) for kv in options(holder)]
            for p, (k, v) in tries:
                add = self.cost(p, k, groups)
                if used + add > self.slots:
                    continue
                after = {**chosen, p: k}
                grown = grow(edges, p, k, {**moves, p: k}, after)
                if grown is None:
                    continue
                names[(p, k)] = v
                search(after, groups | ({(p, k)} if add and
                       not p.startswith("plain/") else frozenset()), used + add, grown)
                if not exact and best[0] is not None:
                    return
            room_now = None if best[0] is None else best[0][0] - 1 - len(chosen)
            failed[seal] = max(failed.get(seal, -1), 10 ** 6 if room_now is None else room)

        lows, highs = self.breaks(deployment_id, package)
        for key, version in closing:
            add = self.cost(package, key, ())
            if self.used + add > self.slots or \
                    self.no_start.get((deployment_id, package, key)) == len(planned):
                continue
            if best[0] is not None and 1 + breaking(lows, highs, key) >= best[0][0]:
                continue                       # each package it breaks moves too: no fewer
            names[(package, key)] = version
            groups = frozenset({(package, key)}) if add and not package.startswith("plain/") \
                else frozenset()
            search({package: key}, groups, self.used + add,
                   self.broken(deployment_id, {**planned, package: key}, {package: key},
                               planned_users))
            if best[0] is None:                # no set starts here while the plan of the
                self.no_start[(deployment_id, package, key)] = len(planned)  # deployment stays
            if best[0] is not None and (best[0][0] == 1 or not exact):
                break
        return None if best[0] is None else best[0][1]   # the exposure's package first


def plan(state, day: int, slots: int) -> list[dict]:
    """The upgrades of the plan for `day` with `slots` (see the module docstring)."""
    ranked = []
    outside: dict = {}                         # advisory -> ([keys], [(key, version)])
    for deployment_id, held in state.exposures.items():
        if not held or day % 7 not in state.deployments[deployment_id]["windows"] or \
                state.frozen(deployment_id, day):
            continue
        for advisory_id, (package, running, _) in held.items():
            if state.accepted_until(deployment_id, advisory_id, day) is not None:
                continue                       # stage 4: accepted on the plan's day
            found = outside.get(advisory_id)
            if found is None:
                ranges = state.ranges[advisory_id]
                yanked = state.yanked.get(package, ())
                rows = [(k, v) for k, v in state.sorted_releases.get(package, ())
                        if k not in yanked and not any(holds(k, low, high)
                                                       for low, high in ranges)]
                found = outside[advisory_id] = ([k for k, _ in rows], rows)
            at = parse(package.split("/", 1)[0], running)
            start = bisect.bisect_right(found[0], at)
            if start < len(found[0]):
                ranked.append((-state.weight(deployment_id, advisory_id, day), deployment_id,
                               advisory_id, package, found[1][start:], tuple(found[0][start:])))
    ranked.sort(key=lambda row: row[:3])
    build = Day(state, day, slots)
    stop = build.work + CHOOSE
    choose(build, worth_of(build, ranked, stop), stop)
    run(build, ranked)
    return build.upgrades


def coverage(state, package: str) -> list:
    """(key, version as released, advisories containing it) of each unyanked release of
    `package`, oldest first; cached until the package gets a release, an advisory or a yank."""
    versions = state.sorted_releases.get(package, [])
    advisories = state.by_package.get(package, [])
    yanked = state.yanked.get(package, ())
    stamp = (len(versions), len(advisories), len(yanked),     # stage 4: amendments and
             sum(len(state.advisories[a]["revs"]) for a in advisories) +   # withdrawals change
             sum(state.advisories[a]["withdrawn_day"] is not None for a in advisories))  # ranges
    cached = state.coverage_cache.get(package)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    table = [(key, v, frozenset(a for a in advisories
                                if any(holds(key, low, high) for low, high in state.ranges[a])))
             for key, v in versions if key not in yanked]
    state.coverage_cache[package] = (stamp, table)
    return table


def worth_of(build: Day, ranked: list, stop: int) -> dict:
    """{(deployment, package): {key: (value, version)}}: the weight today of the open
    exposures moving there closes, less what known advisories would newly weigh. Pairs are
    valued in the order of their heaviest exposure, until the work reaches `stop`."""
    state = build.state
    weights: dict = {}
    for negative, deployment_id, advisory_id, package, _, _ in ranked:
        weights.setdefault((deployment_id, package), {})[advisory_id] = \
            ahead(state, deployment_id, advisory_id, build.day)
    out = {}
    idle = stalled(state, build.day)
    waiting = unseen(state, build.day)
    for (deployment_id, package), held in weights.items():
        if state.deployments[deployment_id]["team_id"] in idle:
            continue
        if build.work >= stop:
            break
        row = state.deployments[deployment_id]
        horizon = gap(state, deployment_id, build.day)
        at = parse(package.split("/", 1)[0], row["packages"][package])
        open_ids = {a for a, e in state.exposures[deployment_id].items() if e[0] == package}
        options = {}
        table = coverage(state, package)
        build.spend(len(table) + 1)
        for key, version, containing in table:
            if not at < key:
                continue
            closed = set(held) - containing      # accepted ones weigh nothing today
            if closed:
                fresh = 0
                for a in containing - open_ids:
                    adv = state.advisories[a]
                    fresh += horizon * row["criticality"] * state.severity_on(a, build.day) * \
                        (10 if adv["exploited_day"] is not None else 1)
                value = sum(held[a] for a in closed) - fresh
                if (deployment_id, package) in waiting and value > 0:
                    value = value * UNSEEN // 100    # may be carried out, reported late
                options[key] = (value, version)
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


def choose(build: Day, values: dict, stop: int) -> None:  # pylint: disable=too-many-locals,too-many-branches
    """Stage 2's choice (most value per slot, one slot for a shared package's version for every
    deployment it is worth something to), each upgrade held to rule 3: one that requirements
    stop on its own is added with the fewest set that lets it, when its slots fit."""
    members: dict[str, list] = {}
    for deployment_id, package in values:
        members.setdefault(package, []).append(deployment_id)

    def worth(package: str, key) -> int:
        total = 0
        for deployment_id in members[package]:
            if package not in build.moved.get(deployment_id, {}):
                got = values[(deployment_id, package)].get(key)
                if got is not None and got[0] > 0:
                    total += got[0]
        return total

    def put(deployment_id: str, package: str, key, version) -> None:
        """Add the move, or the fewest set that makes it hold, when it fits."""
        if package in build.moved.get(deployment_id, {}):
            return
        if build.allows(deployment_id, package, key):
            if build.used + build.cost(package, key, ()) <= build.slots:
                build.add(deployment_id, package, key, version)
            return
        found = build.fewest(deployment_id, package, [(key, version)])
        if found is None:
            return
        extra, groups = 0, set()
        for p, k, _ in found:
            if p.startswith("plain/") or ((p, k) not in build.groups and (p, k) not in groups):
                extra += 1
                groups.add((p, k))
        if build.used + extra <= build.slots:
            for p, k, v in found:
                build.add(deployment_id, p, k, v)

    heap = []
    for (deployment_id, package), options in values.items():
        if package.startswith("plain/"):
            value, key, version = best(options)
            if value > 0:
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
    paid: dict[str, list] = {}
    while heap and build.used < build.slots and build.work < stop:
        negative, kind, tie, package, key, version = heapq.heappop(heap)
        if kind == 0:
            put(tie, package, key, version)
            continue
        now = worth(package, key)
        if now <= 0:
            continue
        if now != -negative:
            heapq.heappush(heap, (-now, 1, tie, package, key, version))
            continue
        paid.setdefault(package, []).append((key, version))
        for deployment_id in members[package]:
            got = values[(deployment_id, package)].get(key)
            if got is not None and got[0] > 0 and build.work < stop:
                put(deployment_id, package, key, version)
    for (deployment_id, package), options in values.items():   # free rides on paid versions
        if package.startswith("plain/") or package in build.moved.get(deployment_id, {}) or \
                package not in paid:
            continue
        free = sorted(((options[k][0], k, v) for k, v in paid.get(package, ()) if k in options),
                      reverse=True)
        for value, key, version in free:
            if value > 0 and (package, key) in build.groups and \
                    build.allows(deployment_id, package, key):
                build.add(deployment_id, package, key, version)
                break


def run(build: Day, ranked: list) -> None:  # pylint: disable=too-many-locals
    """The walks and set steps of the policy over `ranked`."""
    by_pair: dict[tuple, list] = {}            # (deployment, package) -> positions
    by_deployment: dict[str, list] = {}
    for i, row in enumerate(ranked):
        by_pair.setdefault((row[1], row[3]), []).append(i)
        by_deployment.setdefault(row[1], []).append(i)
    seals = [(d, p, keys) for _, d, _, p, _, keys in ranked]
    wanted_by: dict[str, set] = {}             # package -> packages some release requires it of
    for package, releases in build.state.requires.items():
        for reqs in releases.values():
            for dep, _ in reqs:
                wanted_by.setdefault(dep, set()).add(package)
    done: set = {(d, p) for d, moved in build.moved.items() for p in moved}
    pending = list(range(len(ranked)))         # heap of positions a walk must look at
    queued = set(pending)
    touch: dict[str, int] = {}                 # deployment -> changes that may enable a set
    no_set: dict = {}                          # (deployment, package, closing) -> touch
    stuck: dict = {}                           # (deployment, package) -> touch
    set_pending = list(range(len(ranked)))     # heap of positions the set step must look at
    set_queued = set(set_pending)

    def recheck(deployment_id: str) -> None:
        """The deployment's part of the plan changed: its exposures may now have a set."""
        for i in by_deployment.get(deployment_id, ()):
            if i not in set_queued:
                set_queued.add(i)
                heapq.heappush(set_pending, i)

    def changed(deployment_id: str, package: str, key) -> None:
        """Mark what moving `package` to `key` on `deployment_id` may have made addable.
        A passed-over exposure of that deployment can only become addable when its package
        is tied to the moved one by a requirement: one the moved package had or now has, or
        one some release of its own package has on it. A new shared slot never makes one
        addable: it is only taken while slots remain, and it saves no more than it uses."""
        touch[deployment_id] = touch.get(deployment_id, 0) + 1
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
            _, deployment_id, _, package, closing, _ = ranked[i]
            if (deployment_id, package) in done:
                continue
            found = build.single(deployment_id, package, closing)
            if found is None:
                continue
            key, version = found
            build.add(deployment_id, package, key, version)
            done.add((deployment_id, package))
            changed(deployment_id, package, key)
            recheck(deployment_id)
        while set_pending:                     # set step: the first exposure with a set
            i = heapq.heappop(set_pending)
            set_queued.discard(i)
            _, deployment_id, _, package, closing, _ = ranked[i]
            if (deployment_id, package) in done:
                continue
            seal = seals[i]
            now = touch.get(deployment_id, 0)
            if no_set.get(seal) == now or stuck.get((deployment_id, package)) == now:
                continue
            if build.stuck(deployment_id, package):
                stuck[(deployment_id, package)] = now
                continue
            found = build.fewest(deployment_id, package, closing)
            if found is None:
                no_set[seal] = touch.get(deployment_id, 0)
                continue
            for p, key, version in found:
                build.add(deployment_id, p, key, version)
                done.add((deployment_id, p))
                changed(deployment_id, p, key)
            recheck(deployment_id)
            break
        else:
            return
