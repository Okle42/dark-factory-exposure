"""The Exposure service: validation, callers, state and its changes (spec stages 1 to 3).

`Service.handle` takes one HTTP request and returns (status, payload). Requests are checked
in the order of spec §4: token, permission, path ids, body, repeated key (§12), stale_time
(§3), then the state the request needs. Every state change is an *effect*: a small dict that
`State.apply` carries out and that the journal stores, so a restart replays the same effects.
"""
from __future__ import annotations

import bisect
import hashlib
import hmac
import itertools
import json
import re
import threading
from urllib.parse import parse_qs, unquote

import planner
from rules import ECOSYSTEMS, fix_by, inside, parse

from store import Store

PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
FORMAT = "exposure-service-export/4"
STAGE3_FORMAT = "exposure-service-export/3"    # what the stage-3 service exported
STAGE2_FORMAT = "exposure-service-export/2"    # what the stage-2 service exported
STAGE1_FORMAT = "exposure-service-export/1"    # what the stage-1 service exported
BIG = 1 << 62                                     # a span still open closes after every day
LATE = 14                                         # stage 4: how many days a scan may lag
SIGNING = b"exposure-service-export-signature"   # marks documents this service produced


class ApiError(Exception):
    """A refusal: HTTP status and error code (spec §4)."""

    def __init__(self, status: int, code: str, message: str | None = None):
        super().__init__(message or code)
        self.status, self.code, self.message = status, code, message or code


def invalid(message: str) -> ApiError:
    return ApiError(422, "validation_failed", message)


def error_body(err: ApiError) -> dict:
    return {"error": {"code": err.code, "message": err.message}}


# ---- validation helpers --------------------------------------------------------------------

def is_int(value) -> bool:
    return type(value) is int  # bool is not an integer here


def need_object(value, fields: set[str], optional: set[str] = frozenset(), what="body") -> dict:
    """`value` must be an object with every field of `fields`, any of `optional`, nothing
    else."""
    if not isinstance(value, dict):
        raise invalid(f"{what} must be an object")
    extra = set(value) - fields - optional
    if extra:
        raise invalid(f"{what} has unknown fields {sorted(extra)}")
    missing = fields - set(value)
    if missing:
        raise invalid(f"{what} is missing {sorted(missing)}")
    return value


def need_int(value, low: int, high: int | None, what: str) -> int:
    if not is_int(value) or value < low or (high is not None and value > high):
        raise invalid(f"{what} must be an integer from {low}" +
                      (f" to {high}" if high is not None else " up"))
    return value


def need_day(body: dict) -> int:
    return need_int(body["day"], 0, None, "day")


def need_id(value, what: str) -> str:
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise invalid(f"{what} is not a valid id")
    return value


def need_token(value, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise invalid(f"{what} must be a non-empty string")
    return value


def need_windows(value) -> list[int]:
    if not isinstance(value, list) or not value or \
            not all(is_int(w) and 0 <= w <= 6 for w in value) or len(set(value)) != len(value):
        raise invalid("windows must be a non-empty list of distinct integers from 0 to 6")
    return list(value)


def canonical(body) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def parse_json(raw: bytes):
    def no_constant(name):
        raise ValueError(name)
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=no_constant)
    except (ValueError, UnicodeDecodeError) as exc:
        raise invalid("body is not JSON") from exc


# ---- state ---------------------------------------------------------------------------------

def need_package(value) -> str:
    if not isinstance(value, str) or not PACKAGE.fullmatch(value):
        raise invalid("package is not a valid name")
    return value


def need_ecosystem(body: dict) -> str:
    """A body's optional `ecosystem`; `plain` when it has none."""
    ecosystem = body.get("ecosystem", "plain")
    if not isinstance(ecosystem, str) or ecosystem not in ECOSYSTEMS:
        raise invalid("ecosystem must be one of plain, wren, heron, crane")
    return ecosystem


def need_version(ecosystem: str, value, what: str = "version"):
    """The order key of `value` as a version of `ecosystem`."""
    try:
        return parse(ecosystem, value)
    except (ValueError, TypeError) as exc:
        raise invalid(f"{what} is not a {ecosystem} version") from exc


def need_range(ecosystem: str, r, what: str = "range") -> None:
    """A §3 range object in `ecosystem`'s order: introduced older than fixed when both are set."""
    need_object(r, {"introduced", "fixed"}, what=what)
    ends = [None if r[k] is None else need_version(ecosystem, r[k], k)
            for k in ("introduced", "fixed")]
    if None not in ends and not ends[0] < ends[1]:
        raise invalid("introduced must be older than fixed")


def need_requires(ecosystem: str, name: str, value) -> list[dict]:
    """A release's `requires` (stage 3 "Requirements"), as written."""
    if not isinstance(value, list) or len(value) > 10:
        raise invalid("requires must be a list of at most 10 requirements")
    seen = set()
    for req in value:
        need_object(req, {"package", "range"}, what="requirement")
        need_package(req["package"])
        if req["package"] == name:
            raise invalid("a release cannot require its own package")
        if req["package"] in seen:
            raise invalid("a package is required at most once per release")
        seen.add(req["package"])
        need_range(ecosystem, req["range"], "requirement range")
    return [{"package": r["package"], "range": {"introduced": r["range"]["introduced"],
                                                "fixed": r["range"]["fixed"]}} for r in value]


def split_key(key: str) -> tuple[str, str]:
    """`<ecosystem>/<package>` -> (ecosystem, package)."""
    ecosystem, _, package = key.partition("/")
    return ecosystem, package


def range_keys(ecosystem: str, ranges: list[dict]) -> list[tuple]:
    return [(None if r["introduced"] is None else parse(ecosystem, r["introduced"]),
             None if r["fixed"] is None else parse(ecosystem, r["fixed"])) for r in ranges]



class State:  # pylint: disable=too-many-instance-attributes,too-many-public-methods
    """Everything the service knows. Indexes are rebuilt from the document form."""

    def __init__(self):
        self.highest = 0
        self.teams: dict[str, dict] = {}
        self.tokens: dict[str, str] = {}          # live token -> caller id
        self.held: dict[str, str] = {}            # caller id -> live token
        self.used: set[str] = set()               # every token any caller holds or held
        self.deployments: dict[str, dict] = {}
        self.idem: dict[tuple[str, str], list] = {}   # (caller, key) -> [path, canon, st, payload]
        self.token_log: list = []                 # [day, caller] of every new token
        self.releases: dict[str, list] = {}       # eco/package -> [[as written, day, requires]]
        self.advisories: dict[str, dict] = {}
        self.exposures: dict[str, dict[str, list]] = {}  # dep -> adv -> [eco/pkg, version, opened]
        self.plans: dict[int, dict] = {}
        self.scan_log: list = []                  # [deployment, day, {eco/pkg: version}]
        self.change_log: list = []                # [deployment, day, criticality, windows]
        self.yanks: list = []                     # [eco/package, version as released, day]
        self.freezes: dict[str, list] = {}        # deployment -> [[from, until, day]]
        self.floor = 0                            # lowest day as_of may name
        self.spans: dict[str, dict] = {}          # dep -> adv -> [[opened, closed or None]]
        self.accepts: dict[tuple, list] = {}      # (dep, adv) -> [[from, until, seq]]
        self.seq = 0                              # effects accepted so far
        self.rises: list = []                     # [day, seq] of each effect raising highest
        self.settled = 0                          # lowest day a late scan or `known` may name
        self.initial: dict[str, list] = {}        # dep -> [criticality, windows] at reset
        self.index()

    def index(self) -> None:
        """Rebuild derived indexes from the primary data."""
        self.released: dict[str, dict] = {}       # eco/package -> version key -> as released
        self.summary_now = None                   # GET /summary of the current day, until a change
        self.requires: dict[str, dict] = {}       # eco/package -> version key -> [(eco/pkg, range)]
        self.sorted_releases: dict[str, list] = {}  # eco/package -> [(key, as released)]
        for package, rows in self.releases.items():
            ecosystem = split_key(package)[0]
            self.released[package] = {parse(ecosystem, v): v for v, _, _ in rows}
            self.requires[package] = {parse(ecosystem, v): self.requirement_keys(ecosystem, reqs)
                                      for v, _, reqs in rows}
            self.sorted_releases[package] = sorted(
                ((k, v) for k, v in self.released[package].items()), key=lambda kv: kv[0])
        self.by_package: dict[str, list[str]] = {}
        self.ranges: dict[str, list[tuple]] = {}  # advisory -> [(introduced key, fixed key)]
        for advisory_id, adv in sorted(self.advisories.items()):
            self.by_package.setdefault(f"{adv['ecosystem']}/{adv['package']}", []).append(
                advisory_id)
            self.ranges[advisory_id] = [] if adv["withdrawn_day"] is not None else \
                range_keys(adv["ecosystem"], adv["ranges"])
        self.yanked: dict[str, set] = {}          # eco/package -> version keys yanked
        for package, v, _ in self.yanks:
            self.yanked.setdefault(package, set()).add(parse(split_key(package)[0], v))
        self.runners: dict[str, set[str]] = {}
        for deployment_id, row in self.deployments.items():
            for package in row["packages"]:
                self.runners.setdefault(package, set()).add(deployment_id)
            self.exposures.setdefault(deployment_id, {})
        self.order: list | None = None             # sorted (dep, adv) of open exposures
        self.coverage_cache: dict = {}            # planner: package -> (stamp, table)
        self.via_cache: dict = {}                 # deployment -> (stamp, {eco/pkg: [names]})
        self.changes_by: dict[str, list] = {}     # dep -> [[day, criticality, windows]]
        for deployment_id, day, criticality, windows, _ in self.change_log:
            self.changes_by.setdefault(deployment_id, []).append([day, criticality, windows])
        self.scans_by: dict[str, tuple] = {}      # dep -> ([days], [scan_log positions])
        for i, (deployment_id, day, _, _) in sorted(enumerate(self.scan_log),
                                                    key=lambda row: (row[1][1], row[0])):
            days, where = self.scans_by.setdefault(deployment_id, ([], []))
            days.append(day)          # in (day, seq) order: a late scan sits by its day
            where.append(i)
        self.hist = None                          # see `history`
        self.hist_stamp = -1
        self.summary_past: dict = {}              # day -> GET /summary as_of that day
        self.known_cache: dict = {}               # (day, known) -> see `known_state`
        self.rev_keys: dict = {}                  # (advisory, revision) -> range keys
        self.via_past: dict = {}                  # (dep, scan position) -> via table
        self.release_count = sum(len(rows) for rows in self.releases.values())

    @staticmethod
    def requirement_keys(ecosystem: str, reqs: list[dict]) -> list[tuple]:
        """[(eco/package required, (introduced key, fixed key))] of a release's requires."""
        return [(f"{ecosystem}/{r['package']}", range_keys(ecosystem, [r["range"]])[0])
                for r in reqs]

    # -- document form (export, snapshot) --
    def to_doc(self) -> dict:
        state = {
            "highest": self.highest,
            "teams": sorted(self.teams),
            "held": self.held,
            "used": sorted(self.used),
            "deployments": self.deployments,
            "idem": [[c, k, *rec] for (c, k), rec in self.idem.items()],
            "token_log": self.token_log,
            "releases": self.releases,
            "advisories": self.advisories,
            "exposures": [[d, a, *e] for d, held in self.exposures.items()
                          for a, e in held.items()],
            "plans": [self.plans[d] for d in sorted(self.plans)],
            "scan_log": self.scan_log,
            "change_log": self.change_log,
            "yanks": self.yanks,
            "freezes": self.freezes,
            "floor": self.floor,
            "spans": [[d, a, *span] for d, held in self.spans.items()
                      for a, spans in held.items() for span in spans],
            "accepts": [[d, a, *row] for (d, a), rows in self.accepts.items() for row in rows],
            "seq": self.seq,
            "rises": self.rises,
            "settled": self.settled,
            "initial": self.initial,
        }
        text = canonical(state)
        return {"format": FORMAT, "state": state,
                "signature": hmac.new(SIGNING, text.encode(), hashlib.sha256).hexdigest()}

    @classmethod
    def from_doc(cls, doc) -> "State":
        """The state a document describes; ValueError for a document this service did not
        produce."""
        if not isinstance(doc, dict) or \
                doc.get("format") not in (FORMAT, STAGE3_FORMAT, STAGE2_FORMAT,
                                          STAGE1_FORMAT) or \
                set(doc) != {"format", "state", "signature"} or \
                not isinstance(doc["signature"], str):
            raise ValueError("not an export of this service")
        state = doc["state"]
        want = hmac.new(SIGNING, canonical(state).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, doc["signature"]):
            raise ValueError("signature does not match")
        if doc["format"] == STAGE1_FORMAT:
            state = from_stage1(state)
        if doc["format"] in (STAGE1_FORMAT, STAGE2_FORMAT):
            state = from_stage2(state)
        if doc["format"] != FORMAT:
            state = from_stage3(state)
        made = cls()
        made.highest = state["highest"]
        made.teams = {t: {"team_id": t} for t in state["teams"]}
        made.held = dict(state["held"])
        made.tokens = {token: caller for caller, token in made.held.items()}
        made.used = set(state["used"])
        made.deployments = state["deployments"]
        made.idem = {(c, k): rec for c, k, *rec in state["idem"]}
        made.token_log = state["token_log"]
        made.releases = state["releases"]
        made.advisories = state["advisories"]
        made.exposures = {d: {} for d in made.deployments}
        for d, a, *e in state["exposures"]:
            made.exposures[d][a] = e
        made.plans = {p["day"]: p for p in state["plans"]}
        made.scan_log = state["scan_log"]
        made.change_log = state["change_log"]
        made.yanks = state["yanks"]
        made.freezes = state["freezes"]
        made.floor = state["floor"]
        for d, a, opened, closed in state["spans"]:
            made.spans.setdefault(d, {}).setdefault(a, []).append([opened, closed])
        for d, a, *row in state["accepts"]:
            made.accepts.setdefault((d, a), []).append(row)
        made.seq = state["seq"]
        made.rises = state["rises"]
        made.settled = state["settled"]
        made.initial = state["initial"]
        made.index()
        return made

    @classmethod
    def from_reset(cls, body: dict) -> "State":
        made = cls()
        for team in body["teams"]:
            made.teams[team["team_id"]] = {"team_id": team["team_id"]}
            made.held[f"team:{team['team_id']}"] = team["token"]
        for role_name in ("feed", "scanner", "ops"):
            made.held[role_name] = body[f"{role_name}_token"]
        made.tokens = {token: caller for caller, token in made.held.items()}
        made.used = set(made.tokens)
        for row in body["deployments"]:
            made.deployments[row["deployment_id"]] = {
                "deployment_id": row["deployment_id"], "team_id": row["team_id"],
                "criticality": row["criticality"], "windows": list(row["windows"]),
                "packages": {}, "last_scan_day": None}
            made.initial[row["deployment_id"]] = [row["criticality"], list(row["windows"])]
        made.index()
        return made

    # -- effects --
    def apply(self, effect: dict) -> None:
        self.summary_now = None
        getattr(self, f"apply_{effect['t']}")(effect)
        if effect["day"] > self.highest:
            self.rises.append([effect["day"], self.seq])
            self.highest = effect["day"]
        self.seq += 1

    def cutoff(self, known: int):
        """The seq of the first effect with a day above `known`, or None if there is none."""
        i = bisect.bisect_right(self.rises, [known, float("inf")])
        return self.rises[i][1] if i < len(self.rises) else None

    def apply_token(self, effect: dict) -> None:
        caller, token = effect["caller"], effect["token"]
        old = self.held.get(caller)
        if old is not None:
            self.tokens.pop(old, None)
        self.held[caller] = token
        self.tokens[token] = caller
        self.used.add(token)
        self.token_log.append([effect["day"], caller])

    def apply_release(self, effect: dict) -> None:
        package, v, reqs = effect["package"], effect["version"], effect["requires"]
        ecosystem = split_key(package)[0]
        key = parse(ecosystem, v)
        self.releases.setdefault(package, []).append([v, effect["day"], reqs])
        self.released.setdefault(package, {})[key] = v
        self.requires.setdefault(package, {})[key] = self.requirement_keys(ecosystem, reqs)
        self.release_count += 1
        rows = self.sorted_releases.setdefault(package, [])
        rows.insert(bisect.bisect_left([k for k, _ in rows], key), (key, v))

    # an exposure opens and closes at moments; spans keep [opened, closed) by day, and a span
    # that closes the day it opened never held at the end of a day, so it is dropped
    def open_exposure(self, deployment_id: str, advisory_id: str, package: str, running: str,
                      day: int) -> None:
        self.exposures[deployment_id][advisory_id] = [package, running, day]
        self.spans.setdefault(deployment_id, {}).setdefault(advisory_id, []).append([day, None])
        self.order = None

    def close_exposure(self, deployment_id: str, advisory_id: str, day: int) -> None:
        del self.exposures[deployment_id][advisory_id]
        spans = self.spans[deployment_id][advisory_id]
        if spans[-1][0] == day:
            spans.pop()
            if not spans:
                del self.spans[deployment_id][advisory_id]
        else:
            spans[-1][1] = day
        self.order = None

    def recheck(self, advisory_id: str, day: int) -> None:
        """Open and close the advisory's exposures after its ranges changed on `day`."""
        adv = self.advisories[advisory_id]
        package = f"{adv['ecosystem']}/{adv['package']}"
        for deployment_id in sorted(self.runners.get(package, ())):
            running = self.deployments[deployment_id]["packages"][package]
            now = inside(parse(adv["ecosystem"], running), self.ranges[advisory_id])
            held = advisory_id in self.exposures[deployment_id]
            if now and not held:
                self.open_exposure(deployment_id, advisory_id, package, running, day)
            elif held and not now:
                self.close_exposure(deployment_id, advisory_id, day)

    def apply_advisory(self, effect: dict) -> None:
        adv = dict(effect["advisory"])
        advisory_id, ecosystem = adv["advisory_id"], adv["ecosystem"]
        package = f"{ecosystem}/{adv['package']}"
        adv.update(amended_day=None, withdrawn_day=None, flagged=None,
                   revs=[[effect["day"], self.seq, adv["ranges"], adv["severity"]]])
        self.advisories[advisory_id] = adv
        self.ranges[advisory_id] = range_keys(ecosystem, adv["ranges"])
        bisect.insort(self.by_package.setdefault(package, []), advisory_id)
        self.recheck(advisory_id, effect["day"])

    def apply_amend(self, effect: dict) -> None:
        advisory_id, day = effect["advisory_id"], effect["day"]
        adv = self.advisories[advisory_id]
        if "severity" in effect:
            adv["severity"] = effect["severity"]
        adv["amended_day"] = day
        adv["revs"].append([day, self.seq, effect.get("ranges", adv["ranges"]), adv["severity"]])
        if "ranges" in effect:
            adv["ranges"] = effect["ranges"]
            self.ranges[advisory_id] = range_keys(adv["ecosystem"], adv["ranges"])
            self.recheck(advisory_id, day)

    def apply_withdraw(self, effect: dict) -> None:
        advisory_id, day = effect["advisory_id"], effect["day"]
        self.advisories[advisory_id]["withdrawn_day"] = day
        self.advisories[advisory_id]["gone"] = self.seq
        self.ranges[advisory_id] = []
        self.recheck(advisory_id, day)

    def apply_exploited(self, effect: dict) -> None:
        adv = self.advisories[effect["advisory_id"]]
        adv["exploited_day"] = effect.get("since", effect["day"])
        adv["flagged"] = self.seq
        self.summary_past.clear()

    def apply_accept(self, effect: dict) -> None:
        self.accepts.setdefault((effect["deployment_id"], effect["advisory_id"]), []).append(
            [effect["day"], effect["until"], self.seq])

    def apply_scan(self, effect: dict) -> None:
        deployment_id, day = effect["deployment_id"], effect["day"]
        if day < self.highest:
            self.late_scan(effect)
            return
        row = self.deployments[deployment_id]
        for package in row["packages"]:
            self.runners[package].discard(deployment_id)
        row["packages"] = dict(effect["packages"])
        row["last_scan_day"] = day
        for package in row["packages"]:
            self.runners.setdefault(package, set()).add(deployment_id)
        held = self.exposures[deployment_id]
        now: dict[str, list] = {}
        for package, running in row["packages"].items():
            at = parse(split_key(package)[0], running)
            for advisory_id in self.by_package.get(package, ()):
                if inside(at, self.ranges[advisory_id]):
                    now[advisory_id] = [package, running]
        for advisory_id in [a for a in held if a not in now]:
            self.close_exposure(deployment_id, advisory_id, day)
        for advisory_id, (package, running) in now.items():
            if advisory_id in held:
                held[advisory_id][1] = running
            else:
                self.open_exposure(deployment_id, advisory_id, package, running, day)
        self.via_cache.pop(deployment_id, None)
        days, where = self.scans_by.setdefault(deployment_id, ([], []))
        days.append(day)
        where.append(len(self.scan_log))
        self.scan_log.append([deployment_id, day, effect["packages"], self.seq])

    def late_scan(self, effect: dict) -> None:
        """Stage 4 "Late scans": a scan dated before the highest day. It goes in the
        deployment's scans in (day, seq) order, and the deployment's exposures are worked out
        again from its day on."""
        deployment_id, day = effect["deployment_id"], effect["day"]
        days, where = self.scans_by.setdefault(deployment_id, ([], []))
        i = bisect.bisect_right(days, day)
        days.insert(i, day)
        where.insert(i, len(self.scan_log))
        self.scan_log.append([deployment_id, day, effect["packages"], self.seq])
        row = self.deployments[deployment_id]
        for package in row["packages"]:
            self.runners[package].discard(deployment_id)
        row["packages"] = dict(self.scan_log[where[-1]][2])
        row["last_scan_day"] = days[-1]
        for package in row["packages"]:
            self.runners.setdefault(package, set()).add(deployment_id)
        spans, _ = self.derive(deployment_id, day)
        self.spans[deployment_id] = spans
        self.exposures[deployment_id] = {}
        for advisory_id, rows in spans.items():
            if rows[-1][1] is None:
                package = self.package_of(advisory_id)
                self.exposures[deployment_id][advisory_id] = [
                    package, row["packages"][package], rows[-1][0]]
        self.order = None
        self.via_cache.pop(deployment_id, None)
        self.hist_stamp = -1
        self.summary_past.clear()

    def covering(self, advisory_id: str, moment: tuple):
        """The range keys of an advisory at `moment` (day, seq), or None if it covers
        nothing then (not yet published, or withdrawn)."""
        adv = self.advisories[advisory_id]
        if adv["withdrawn_day"] is not None and (adv["withdrawn_day"], adv["gone"]) <= moment:
            return None
        found = None
        for i, rev in enumerate(adv["revs"]):
            if (rev[0], rev[1]) > moment:
                break
            found = i
        if found is None:
            return None
        keys = self.rev_keys.get((advisory_id, found))
        if keys is None:
            keys = self.rev_keys[(advisory_id, found)] = range_keys(
                adv["ecosystem"], adv["revs"][found][2])
        return keys

    def derive(self, deployment_id: str, start: int, stop: int | None = None,  # pylint: disable=too-many-locals,too-many-branches
               cut: int | None = None) -> tuple:
        """(spans, running at the end) of a deployment's exposures worked out again moment by
        moment from day `start` (up to day `stop`), counting only scans with seq below `cut`.
        What holds at the end of day start - 1 is as now known; no scan left out is dated
        before `start`."""
        spans: dict[str, list] = {}
        for advisory_id, rows in self.spans.get(deployment_id, {}).items():
            kept = [[opened, None if closed is None or closed >= start else closed]
                    for opened, closed in rows if opened < start]
            if kept:
                spans[advisory_id] = kept
        before = self.scan_at(deployment_id, start - 1)
        running = {} if before is None else self.scan_log[before][2]
        moments = []
        days, where = self.scans_by.get(deployment_id, ((), ()))
        ran = set(running)
        for i in range(bisect.bisect_left(days, start), len(days)):
            if stop is not None and days[i] > stop:
                break
            _, day, packages, seq = self.scan_log[where[i]]
            if cut is None or seq < cut:
                moments.append((day, seq, packages, None))
                ran.update(packages)
        for package in ran:
            for advisory_id in self.by_package.get(package, ()):
                adv = self.advisories[advisory_id]
                for day, seq, *_ in adv["revs"]:
                    if day >= start and (stop is None or day <= stop):
                        moments.append((day, seq, None, advisory_id))
                gone = adv["withdrawn_day"]
                if gone is not None and gone >= start and (stop is None or gone <= stop):
                    moments.append((gone, adv["gone"], None, advisory_id))
        moments.sort(key=lambda m: (m[0], m[1]))
        for day, seq, packages, changed in moments:
            if packages is not None:
                running = packages
                check = {a for p in running for a in self.by_package.get(p, ())}
                check.update(a for a, rows in spans.items() if rows[-1][1] is None)
            else:
                check = {changed}
            for advisory_id in sorted(check):
                package = self.package_of(advisory_id)
                v = running.get(package)
                keys = None if v is None else self.covering(advisory_id, (day, seq))
                now = keys is not None and inside(parse(split_key(package)[0], v), keys)
                rows = spans.get(advisory_id)
                held = rows is not None and rows[-1][1] is None
                if now and not held:
                    spans.setdefault(advisory_id, []).append([day, None])
                elif held and not now:
                    if rows[-1][0] == day:
                        rows.pop()
                        if not rows:
                            del spans[advisory_id]
                    else:
                        rows[-1][1] = day
        return spans, running

    def apply_change(self, effect: dict) -> None:
        row = self.deployments[effect["deployment_id"]]
        if "criticality" in effect:
            row["criticality"] = effect["criticality"]
        if "windows" in effect:
            row["windows"] = list(effect["windows"])
        self.change_log.append([effect["deployment_id"], effect["day"],
                                effect.get("criticality"), effect.get("windows"), self.seq])
        self.changes_by.setdefault(effect["deployment_id"], []).append(
            [effect["day"], effect.get("criticality"), effect.get("windows")])

    def apply_yank(self, effect: dict) -> None:
        package = effect["package"]
        self.yanks.append([package, effect["version"], effect["day"]])
        self.yanked.setdefault(package, set()).add(parse(split_key(package)[0],
                                                         effect["version"]))

    def apply_freeze(self, effect: dict) -> None:
        self.freezes.setdefault(effect["deployment_id"], []).append(
            [effect["from"], effect["until"], effect["day"]])

    def frozen(self, deployment_id: str, day: int) -> bool:
        return any(start <= day <= until for start, until, _ in
                   self.freezes.get(deployment_id, ()))

    def apply_plan(self, effect: dict) -> None:
        self.plans[effect["day"]] = {"day": effect["day"], "slots": effect["slots"],
                                     "upgrades": effect["upgrades"]}

    # -- reads --
    def deployment_view(self, deployment_id: str) -> dict:
        row = self.deployments[deployment_id]
        return deployment_record(deployment_id, row["team_id"], row["criticality"],
                                 row["windows"], row["packages"], row["last_scan_day"])

    # -- stored answers (§12) kept compact: a scan's or a plan's answer is rebuilt from the
    # scan log or the plan it reports, so the export does not hold them twice --
    def compact(self, effect, status: int, payload):
        if effect is not None and status in (200, 201):
            if effect["t"] == "scan":
                row = self.deployments[effect["deployment_id"]]
                return {"$ref": "scan", "at": self.scans_by[effect["deployment_id"]][1][-1],
                        "day": row["last_scan_day"],
                        "criticality": row["criticality"], "windows": list(row["windows"])}
            if effect["t"] == "plan":
                return {"$ref": "plan", "day": effect["day"]}
        return payload

    def expand(self, stored):
        if not isinstance(stored, dict) or "$ref" not in stored:
            return stored
        if stored["$ref"] == "plan":
            plan = self.plans[stored["day"]]
            return {"plan": {"day": plan["day"], "slots": plan["slots"],
                             "upgrades": [dict(u) for u in plan["upgrades"]]}}
        deployment_id, day, running, _ = self.scan_log[stored["at"]]
        day = stored.get("day", day)
        return {"deployment": deployment_record(
            deployment_id, self.deployments[deployment_id]["team_id"], stored["criticality"],
            stored["windows"], running, day)}

    def advisory_view(self, advisory_id: str) -> dict:
        adv = self.advisories[advisory_id]
        return {"advisory_id": advisory_id, "ecosystem": adv["ecosystem"],
                "package": adv["package"],
                "ranges": [dict(r) for r in adv["ranges"]], "severity": adv["severity"],
                "likelihood": adv["likelihood"], "published_day": adv["published_day"],
                "exploited_day": adv["exploited_day"], "amended_day": adv["amended_day"],
                "withdrawn_day": adv["withdrawn_day"]}

    def open_order(self) -> list:
        if self.order is None:
            self.order = sorted((d, a) for d, held in self.exposures.items() for a in held)
        return self.order

    def via(self, deployment_id: str) -> dict:
        """{eco/package run: [names of the top-level packages that reach it]} (stage 3
        "Top-level packages"). Cached until the deployment is scanned or a release arrives."""
        cached = self.via_cache.get(deployment_id)
        if cached is not None and cached[0] == self.release_count:
            return cached[1]
        table = self.via_table(self.deployments[deployment_id]["packages"])
        self.via_cache[deployment_id] = (self.release_count, table)
        return table

    def via_table(self, running: dict) -> dict:
        """via for each package of `running` ({eco/package: version as written})."""
        edges: dict[str, list] = {}
        required: set[str] = set()
        for package, version in running.items():
            ecosystem = split_key(package)[0]
            reqs = self.requires.get(package, {}).get(parse(ecosystem, version), ())
            edges[package] = [p for p, _ in reqs if p in running]
            required.update(edges[package])
        reach: dict[str, set] = {package: set() for package in running}
        for top in running:
            if top in required:
                continue
            name = split_key(top)[1]
            stack, seen = [top], {top}
            while stack:
                package = stack.pop()
                reach[package].add(name)
                for nxt in edges[package]:
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
        return {package: sorted(names) for package, names in reach.items()}

    # -- the past (stage 3 "Reading the past"): the end of `day`, day < highest --
    def scan_at(self, deployment_id: str, day: int):
        """The scan_log position of the deployment's latest scan up to `day`, or None."""
        days, where = self.scans_by.get(deployment_id, ((), ()))
        i = bisect.bisect_right(days, day)
        return where[i - 1] if i else None

    def setting_at(self, deployment_id: str, day: int) -> tuple:
        """(criticality, windows) the deployment had at the end of `day`."""
        row = self.deployments[deployment_id]
        criticality, windows = self.initial.get(deployment_id,
                                                [row["criticality"], row["windows"]])
        for changed, new_criticality, new_windows in self.changes_by.get(deployment_id, ()):
            if changed > day:
                break
            if new_criticality is not None:
                criticality = new_criticality
            if new_windows is not None:
                windows = new_windows
        return criticality, list(windows)

    def via_at(self, deployment_id: str, day: int) -> dict:
        position = self.scan_at(deployment_id, day)
        found = self.via_past.get((deployment_id, position))
        if found is None:
            if len(self.via_past) > 5000:
                self.via_past.clear()
            found = self.via_table({} if position is None else self.scan_log[position][2])
            self.via_past[(deployment_id, position)] = found
        return found

    def history(self, day: int) -> tuple:
        """([(dep, adv, opened, closed or BIG)] of every span, sorted, and its [(dep, adv)]
        keys), for reading the end of a `day` below the highest. Requests keep §3's order,
        so a span opened or closed since the list was made did so on a day after every day
        the list was made for: it is made again only for a later day."""
        if day >= self.hist_stamp:
            rows = sorted((d, a, opened, BIG if closed is None else closed)
                          for d, held in self.spans.items()
                          for a, spans in held.items() for opened, closed in spans)
            self.hist = (rows, [(d, a) for d, a, _, _ in rows])
            self.hist_stamp = self.highest
        return self.hist

    def past(self, day: int, start: int = 0):
        """(dep, adv, opened) of each exposure open at the end of `day` (< highest), in
        (dep, adv) order from position `start` of `history(day)`."""
        rows = self.history(day)[0]
        for i in range(start, len(rows)):
            d, a, opened, closed = rows[i]
            if opened <= day < closed:
                yield d, a, opened

    def running_at(self, deployment_id: str, day: int) -> dict:
        position = self.scan_at(deployment_id, day)
        return {} if position is None else self.scan_log[position][2]

    def known_state(self, day: int, known: int) -> tuple:
        """(cut, {dep: ([(adv, opened)], running, via)}) for reading the end of `day` as known
        at the end of day `known` < highest: only requests accepted before the first one
        dated after `known` (seq below `cut`) count. Only scans can be dated up to `day` and
        accepted after it, so a deployment with none of those reads as now known; the others
        are worked out again from the first such scan. Final, so cached."""
        found = self.known_cache.get((day, known))
        if found is not None:
            return found
        cut = self.cutoff(known)
        derived: dict = {}
        for d, (days, where) in self.scans_by.items():
            first = next((days[i] for i in range(bisect.bisect_right(days, day))
                          if self.scan_log[where[i]][3] >= cut), None)
            if first is None:
                continue
            spans, running = self.derive(d, first, day, cut)
            held = sorted((a, rows[-1][0]) for a, rows in spans.items()
                          if rows[-1][0] <= day and (rows[-1][1] is None or day < rows[-1][1]))
            derived[d] = (held, running, self.via_table(running))
        found = (cut, derived)
        if len(self.known_cache) >= 64:
            self.known_cache.pop(next(iter(self.known_cache)))
        self.known_cache[(day, known)] = found
        return found

    def known_rows(self, day: int, known: int, low: tuple | None = None, strict: bool = False):
        """(dep, adv, opened) of each exposure open at the end of `day` as known at the end of
        day `known`, in (dep, adv) order from key `low` on (after it, if `strict`)."""
        derived = self.known_state(day, known)[1]
        rows, keys = self.history(day)
        if low is None:
            start = 0
        else:
            start = (bisect.bisect_right if strict else bisect.bisect_left)(keys, low)
        extra = [(d, a, opened) for d in sorted(derived) for a, opened in derived[d][0]
                 if low is None or (d, a) > low or (not strict and (d, a) == low)]
        j = 0
        for i in range(start, len(rows)):
            d, a, opened, closed = rows[i]
            while j < len(extra) and extra[j][:2] < (d, a):
                yield extra[j]
                j += 1
            if opened <= day < closed and d not in derived:
                yield d, a, opened
        yield from extra[j:]

    def known_view(self, deployment_id: str, advisory_id: str, opened: int, day: int,
                   known: int) -> dict:
        cut, derived = self.known_state(day, known)
        package = self.package_of(advisory_id)
        if deployment_id in derived:
            _, running, via = derived[deployment_id]
        else:
            running, via = self.running_at(deployment_id, day), self.via_at(deployment_id, day)
        return self.record(deployment_id, advisory_id, (package, running[package], opened),
                           day, via, cut)

    def package_of(self, advisory_id: str) -> str:
        adv = self.advisories[advisory_id]
        return f"{adv['ecosystem']}/{adv['package']}"

    def severity_on(self, advisory_id: str, day: int) -> int:
        """The advisory's severity at the end of `day` (stage 4 rule 5)."""
        revs = self.advisories[advisory_id]["revs"]
        if revs[-1][0] <= day:
            return revs[-1][3]
        return [r for r in revs if r[0] <= day][-1][3]

    def accepted_until(self, deployment_id: str, advisory_id: str, day: int):
        """The highest `until` of the acceptances covering `day`, or None."""
        rows = self.accepts.get((deployment_id, advisory_id))
        if not rows:
            return None
        return max((until for start, until, _ in rows if start <= day <= until), default=None)

    def record(self, deployment_id: str, advisory_id: str, row: tuple, day: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
               via: dict, cut: int | None = None) -> dict:
        """An exposure record as read on `day`."""
        package, running, opened = row
        adv = self.advisories[advisory_id]
        due = fix_by(opened, self.severity_on(advisory_id, day))
        until = self.accepted_until(deployment_id, advisory_id, day)
        ecosystem, name = split_key(package)
        return {"deployment_id": deployment_id, "advisory_id": advisory_id,
                "ecosystem": ecosystem, "package": name, "version": running,
                "via": via[package], "opened_day": opened, "fix_by": due,
                "exploited": adv["exploited_day"] is not None and adv["exploited_day"] <= day
                and (cut is None or adv["flagged"] < cut),
                "overdue": day > due and until is None, "accepted_until": until}

    def past_view(self, deployment_id: str, advisory_id: str, opened: int, day: int) -> dict:
        package = self.package_of(advisory_id)
        return self.record(deployment_id, advisory_id,
                           (package, self.running_at(deployment_id, day)[package], opened),
                           day, self.via_at(deployment_id, day))

    def deployment_view_at(self, deployment_id: str, day: int) -> dict:
        criticality, windows = self.setting_at(deployment_id, day)
        position = self.scan_at(deployment_id, day)
        running = {} if position is None else self.scan_log[position][2]
        return deployment_record(deployment_id, self.deployments[deployment_id]["team_id"],
                                 criticality, windows, running,
                                 None if position is None else self.scan_log[position][1])

    def exposure_view(self, deployment_id: str, advisory_id: str) -> dict:
        return self.record(deployment_id, advisory_id,
                           tuple(self.exposures[deployment_id][advisory_id]), self.highest,
                           self.via(deployment_id))

    def weight(self, deployment_id: str, advisory_id: str, day: int) -> int:
        """Spec §11 with stage 4: the weight of an open exposure on `day`; 0 if accepted."""
        if self.accepted_until(deployment_id, advisory_id, day) is not None:
            return 0
        adv = self.advisories[advisory_id]
        opened = self.exposures[deployment_id][advisory_id][2]
        severity = self.severity_on(advisory_id, day)
        exploited = adv["exploited_day"] is not None and adv["exploited_day"] <= day
        late = day > fix_by(opened, severity)
        return self.deployments[deployment_id]["criticality"] * severity * \
            (10 if exploited else 1) * (5 if late else 1)


def deployment_record(deployment_id: str, team_id: str, criticality: int, windows,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                      running: dict, last_scan_day) -> dict:
    """A deployment as GET /deployments/{id} shows it."""
    return {"deployment_id": deployment_id, "team_id": team_id,
            "criticality": criticality, "windows": list(windows),
            "packages": [{"ecosystem": e, "package": p, "version": running[k]}
                         for e, p, k in sorted((*split_key(k), k) for k in running)],
            "last_scan_day": last_scan_day}


def digest(canon: str) -> str:
    """What a stored §12 record keeps of a request body: enough to tell bodies apart."""
    return "#" + hashlib.sha256(canon.encode()).hexdigest()


def from_stage1(state: dict) -> dict:
    """A stage-1 export's state in this service's form: every package in `plain`. Responses
    completed before the export are kept exactly as they were."""
    plain = "plain/"
    made = dict(state)
    made["deployments"] = {
        d: {**row, "packages": {plain + p: v for p, v in row["packages"].items()}}
        for d, row in state["deployments"].items()}
    made["releases"] = {plain + p: [[v, day] for v, day in versions.items()]
                        for p, versions in state["releases"].items()}
    made["advisories"] = {a: {"advisory_id": adv["advisory_id"], "ecosystem": "plain",
                              **{k: v for k, v in adv.items() if k != "advisory_id"}}
                          for a, adv in state["advisories"].items()}
    made["exposures"] = [[d, a, plain + p, v, opened]
                         for d, a, p, v, opened in state["exposures"]]
    made["plans"] = [{**plan, "upgrades": [{"deployment_id": u["deployment_id"],
                                            "ecosystem": "plain", "package": u["package"],
                                            "version": u["version"]}
                                           for u in plan["upgrades"]]}
                     for plan in state["plans"]]
    made["scan_log"] = [[d, day, {plain + p: v for p, v in packages.items()}]
                        for d, day, packages in state["scan_log"]]
    made["yanks"], made["freezes"] = [], {}
    return made


def from_stage2(state: dict) -> dict:
    """A stage-2 export's state in this service's form: its releases require nothing."""
    made = dict(state)
    made["releases"] = {p: [[v, day, []] for v, day in rows]
                        for p, rows in state["releases"].items()}
    made["floor"] = state["highest"]              # no history before the import
    made["segments"] = []
    made["since"] = [[d, a, state["highest"]] for d, a, *_ in state["exposures"]]
    made["initial"] = {d: [row["criticality"], list(row["windows"])]
                       for d, row in state["deployments"].items()}
    return made


def from_stage3(state: dict) -> dict:
    """A stage-3 export's state in this service's form: advisories never amended or
    withdrawn, no acceptances, and each exposure's segments joined into its span."""
    made = dict(state)
    made["advisories"] = {a: {**adv, "amended_day": None, "withdrawn_day": None,
                              "flagged": None if adv["exploited_day"] is None else 0,
                              "revs": [[adv["published_day"], 0, adv["ranges"],
                                        adv["severity"]]]}
                          for a, adv in state["advisories"].items()}
    made["scan_log"] = [[*entry, 0] for entry in state["scan_log"]]
    made["change_log"] = [[*entry, 0] for entry in state["change_log"]]
    opened_now = {(d, a): e[2] for d, a, *e in state["exposures"]}
    closed: dict = {}                             # (dep, adv, opened) -> latest segment end
    for d, a, _, _, opened, _, end in state["segments"]:
        if opened_now.get((d, a)) != opened:
            closed[(d, a, opened)] = max(end, closed.get((d, a, opened), end))
    made["spans"] = sorted([[d, a, opened, end] for (d, a, opened), end in closed.items()] +
                           [[d, a, opened, None] for (d, a), opened in opened_now.items()],
                           key=lambda s: (s[0], s[1], s[2]))
    made["accepts"] = []
    made["seq"] = 1
    made["rises"] = []
    made["settled"] = state["highest"]            # no late scan or `known` before the import
    return made


# ---- reset validation ----------------------------------------------------------------------

def validate_reset(body) -> dict:
    need_object(body, {"teams", "deployments", "feed_token", "scanner_token", "ops_token"})
    if not isinstance(body["teams"], list) or not isinstance(body["deployments"], list):
        raise invalid("teams and deployments must be lists")
    tokens, team_ids, deployment_ids = [], set(), set()
    for team in body["teams"]:
        need_object(team, {"team_id", "token"}, what="team")
        team_id = need_id(team["team_id"], "team_id")
        if team_id in team_ids:
            raise invalid(f"team {team_id} listed twice")
        team_ids.add(team_id)
        tokens.append(need_token(team["token"], "token"))
    for row in body["deployments"]:
        need_object(row, {"deployment_id", "team_id", "criticality", "windows"},
                    what="deployment")
        deployment_id = need_id(row["deployment_id"], "deployment_id")
        if deployment_id in deployment_ids:
            raise invalid(f"deployment {deployment_id} listed twice")
        deployment_ids.add(deployment_id)
        if not isinstance(row["team_id"], str) or row["team_id"] not in team_ids:
            raise invalid(f"deployment {deployment_id} names an unlisted team")
        need_int(row["criticality"], 1, 5, "criticality")
        need_windows(row["windows"])
    for role in ("feed", "scanner", "ops"):
        tokens.append(need_token(body[f"{role}_token"], f"{role}_token"))
    if len(set(tokens)) != len(tokens):
        raise invalid("tokens must be unique")
    return body


# ---- the service ---------------------------------------------------------------------------

class Request:  # pylint: disable=too-few-public-methods
    """One parsed request."""

    def __init__(self, method: str, path: str, query: str, headers, raw: bytes):
        self.method, self.path, self.raw = method, path, raw
        self.query = parse_qs(query, keep_blank_values=True)
        self.headers = headers
        self.caller: str | None = None


ROLE_OF = {"feed": "feed", "scanner": "scanner", "ops": "ops"}


def role(caller: str) -> str:
    return ROLE_OF.get(caller, "team")


class Service:  # pylint: disable=too-many-public-methods
    """Routes, checks and carries out requests under one lock; journals every change."""

    def __init__(self, data_dir: str):
        self.lock = threading.Lock()
        self.store = Store(data_dir)
        doc, entries = self.store.load()
        self.state = State.from_doc(doc) if doc is not None else State()
        for entry in entries:
            self.replay(entry)
        self.store.snapshot(self.state.to_doc())
        ident = r"([^/]+)"
        self.routes = [
            ("GET", re.compile(r"/health"), self.health),
            ("POST", re.compile(r"/_test/reset"), self.reset),
            ("GET", re.compile(r"/_test/export"), self.export),
            ("POST", re.compile(r"/_test/import"), self.import_),
            ("POST", re.compile(r"/tokens"), self.new_token),
            ("POST", re.compile(r"/releases"), self.release),
            ("POST", re.compile(r"/advisories"), self.advise),
            ("POST", re.compile(rf"/advisories/{ident}/exploited"), self.exploited),
            ("POST", re.compile(rf"/advisories/{ident}/amendments"), self.amend),
            ("POST", re.compile(rf"/advisories/{ident}/withdrawal"), self.withdraw),
            ("POST", re.compile(r"/acceptances"), self.accept),
            ("GET", re.compile(rf"/advisories/{ident}"), self.get_advisory),
            ("POST", re.compile(rf"/deployments/{ident}/scans"), self.scan),
            ("POST", re.compile(rf"/deployments/{ident}/changes"), self.change),
            ("GET", re.compile(rf"/deployments/{ident}"), self.get_deployment),
            ("GET", re.compile(r"/exposures"), self.exposures),
            ("POST", re.compile(r"/plans"), self.make_plan),
            ("GET", re.compile(r"/summary"), self.summary),
            ("POST", re.compile(r"/yanks"), self.yank),
            ("POST", re.compile(r"/freezes"), self.freeze),
        ]

    # -- plumbing --
    def handle(self, method: str, path: str, query: str, headers, raw: bytes):
        """(status, JSON bytes or None) for one request. Answers are serialised under the
        lock, so no answer can see a change half made."""
        request = Request(method, path, query, headers, raw)
        matched = False
        for verb, pattern, handler in self.routes:
            found = pattern.fullmatch(path)
            if found:
                matched = True
                if verb == method:
                    args = [unquote(g) for g in found.groups()]
                    with self.lock:
                        try:
                            status, payload = handler(request, *args)
                        except ApiError as err:
                            status, payload = err.status, error_body(err)
                        return status, (None if payload is None else
                                        json.dumps(payload, separators=(",", ":")).encode())
        status, code = (405, "method_not_allowed") if matched else (404, "not_found")
        return status, json.dumps(error_body(ApiError(status, code))).encode()

    def authorise(self, request: Request, *roles: str) -> str:
        header = request.headers.get("Authorization") or ""
        scheme, _, token = header.partition(" ")
        caller = self.state.tokens.get(token.strip()) if scheme.lower() == "bearer" else None
        if caller is None:
            raise ApiError(401, "unauthenticated")
        if role(caller) not in roles:
            raise ApiError(403, "forbidden")
        request.caller = caller
        return caller

    @staticmethod
    def body(request: Request):
        if not request.raw:
            raise invalid("body is required")
        return parse_json(request.raw)

    @staticmethod
    def need_key(request: Request) -> None:
        key = request.headers.get("Idempotency-Key")
        if key is None or not 1 <= len(key) <= 200:
            raise invalid("Idempotency-Key must be 1 to 200 characters")

    def idempotent(self, request: Request, body: dict, act, late: bool = False):
        """§12 and §3 around a validated change: replay a repeated key, refuse a stale day,
        otherwise run `act()` -> (status, effect, respond) and journal it."""
        key = request.headers.get("Idempotency-Key")
        caller = request.caller
        canon = canonical(body)
        mark = digest(canon)
        record = self.state.idem.get((caller, key))
        if record is not None:
            if record[0] != request.path or record[1] not in (mark, canon):
                raise ApiError(409, "idempotency_key_reuse")
            return record[2], self.state.expand(record[3])
        effect = None
        lowest = max(self.state.highest - LATE, self.state.settled) if late else \
            self.state.highest
        if body["day"] < lowest:
            status, payload = 409, error_body(ApiError(409, "stale_time"))
        else:
            try:
                status, effect, respond = act()
                self.state.apply(effect)
                payload = respond()
            except ApiError as err:
                status, payload, effect = err.status, error_body(err), None
        stored = self.state.compact(effect, status, payload)
        self.state.idem[(caller, key)] = [request.path, mark, status, stored]
        self.store.append({"i": [caller, key, request.path, mark, status, stored],
                           "e": effect})
        return status, payload

    def replay(self, entry: dict) -> None:
        caller, key, path, canon, status, payload = entry["i"]
        if entry["e"] is not None:
            self.state.apply(entry["e"])
        self.state.idem[(caller, key)] = [path, canon, status, payload]

    def visible(self, caller: str, deployment_id: str) -> None:
        row = self.state.deployments.get(deployment_id)
        if row is None or (role(caller) == "team" and caller != f"team:{row['team_id']}"):
            raise ApiError(404, "not_found")

    def start(self, request: Request, fields: set[str], optional: set[str] = frozenset()):
        """The key and body checks every change shares: the body as an object with `day`."""
        self.need_key(request)
        body = need_object(self.body(request), fields, optional)
        need_day(body)
        return body

    # -- test endpoints --
    def health(self, request: Request):
        del request
        return 200, {"status": "ok"}

    def reset(self, request: Request):
        body = validate_reset(self.body(request))
        state = State.from_reset(body)
        self.store.snapshot(state.to_doc())
        self.state = state
        return 204, None

    def export(self, request: Request):
        del request
        return 200, self.state.to_doc()

    def import_(self, request: Request):
        doc = self.body(request)
        try:
            state = State.from_doc(doc)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            raise invalid("not a document this service exported") from exc
        self.store.snapshot(state.to_doc())
        self.state = state
        return 204, None

    # -- callers --
    def new_token(self, request: Request):
        self.authorise(request, "ops")
        body = self.start(request, {"token", "day"}, {"role", "team_id"})
        need_token(body["token"], "token")
        if ("role" in body) == ("team_id" in body):
            raise invalid("name exactly one of role and team_id")
        if "role" in body:
            if body["role"] not in ("feed", "scanner"):
                raise invalid("role must be feed or scanner")
            caller = body["role"]
        else:
            caller = f"team:{need_id(body['team_id'], 'team_id')}"

        def act():
            if "team_id" in body and body["team_id"] not in self.state.teams:
                raise ApiError(404, "not_found", "unknown team")
            if body["token"] in self.state.used:
                raise ApiError(409, "token_taken")
            answer = {"token": {**({"role": body["role"]} if "role" in body else
                                   {"team_id": body["team_id"]}), "day": body["day"]}}
            effect = {"t": "token", "caller": caller, "token": body["token"], "day": body["day"]}
            return 200, effect, lambda: answer
        return self.idempotent(request, body, act)

    # -- feed --
    def release(self, request: Request):
        self.authorise(request, "feed")
        body = self.start(request, {"package", "version", "day"}, {"ecosystem", "requires"})
        ecosystem = need_ecosystem(body)
        name = need_package(body["package"])
        v = body["version"]
        key = need_version(ecosystem, v)
        reqs = need_requires(ecosystem, name, body.get("requires", []))
        package = f"{ecosystem}/{name}"

        def act():
            if key in self.state.released.get(package, ()):
                raise ApiError(409, "already_released")
            effect = {"t": "release", "package": package, "version": v, "day": body["day"],
                      "requires": reqs}
            return 201, effect, lambda: {"release": {"ecosystem": ecosystem, "package": name,
                                                      "version": v, "day": body["day"],
                                                      "requires": reqs}}
        return self.idempotent(request, body, act)

    def advise(self, request: Request):
        self.authorise(request, "feed")
        body = self.start(request, {"advisory_id", "package", "ranges", "severity",
                                    "likelihood", "day"}, {"ecosystem"})
        advisory_id = need_id(body["advisory_id"], "advisory_id")
        ecosystem = need_ecosystem(body)
        package = need_package(body["package"])
        ranges = body["ranges"]
        if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
            raise invalid("ranges must hold 1 to 10 ranges")
        for r in ranges:
            need_range(ecosystem, r)
        need_int(body["severity"], 0, 100, "severity")
        need_int(body["likelihood"], 0, 1000, "likelihood")

        def act():
            if advisory_id in self.state.advisories:
                raise ApiError(409, "already_exists")
            adv = {"advisory_id": advisory_id, "ecosystem": ecosystem, "package": package,
                   "ranges": [{"introduced": r["introduced"], "fixed": r["fixed"]}
                              for r in ranges],
                   "severity": body["severity"], "likelihood": body["likelihood"],
                   "published_day": body["day"], "exploited_day": None}
            effect = {"t": "advisory", "advisory": adv, "day": body["day"]}
            return 201, effect, lambda: {"advisory": self.state.advisory_view(advisory_id)}
        return self.idempotent(request, body, act)

    def exploited(self, request: Request, advisory_id: str):
        self.authorise(request, "feed")
        if advisory_id not in self.state.advisories:
            raise ApiError(404, "not_found")
        body = self.start(request, {"day"}, {"since"})
        if "since" in body:
            need_int(body["since"], 0, body["day"], "since")

        def act():
            adv = self.state.advisories[advisory_id]
            if adv["withdrawn_day"] is not None:
                raise ApiError(409, "withdrawn")
            if adv["exploited_day"] is not None:
                raise ApiError(409, "already_exploited")
            if body.get("since", body["day"]) < adv["published_day"]:
                raise ApiError(409, "before_publication")
            effect = {"t": "exploited", "advisory_id": advisory_id, "day": body["day"],
                      **({"since": body["since"]} if "since" in body else {})}
            return 200, effect, lambda: {"advisory": self.state.advisory_view(advisory_id)}
        return self.idempotent(request, body, act)

    def amend(self, request: Request, advisory_id: str):
        self.authorise(request, "feed")
        if advisory_id not in self.state.advisories:
            raise ApiError(404, "not_found")
        body = self.start(request, {"day"}, {"ranges", "severity"})
        if "ranges" not in body and "severity" not in body:
            raise invalid("an amendment needs ranges or severity")
        ecosystem = self.state.advisories[advisory_id]["ecosystem"]
        if "ranges" in body:
            ranges = body["ranges"]
            if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
                raise invalid("ranges must hold 1 to 10 ranges")
            for r in ranges:
                need_range(ecosystem, r)
        if "severity" in body:
            need_int(body["severity"], 0, 100, "severity")

        def act():
            if self.state.advisories[advisory_id]["withdrawn_day"] is not None:
                raise ApiError(409, "withdrawn")
            effect = {"t": "amend", "advisory_id": advisory_id, "day": body["day"]}
            if "ranges" in body:
                effect["ranges"] = [{"introduced": r["introduced"], "fixed": r["fixed"]}
                                    for r in body["ranges"]]
            if "severity" in body:
                effect["severity"] = body["severity"]
            return 200, effect, lambda: {"advisory": self.state.advisory_view(advisory_id)}
        return self.idempotent(request, body, act)

    def withdraw(self, request: Request, advisory_id: str):
        self.authorise(request, "feed")
        if advisory_id not in self.state.advisories:
            raise ApiError(404, "not_found")
        body = self.start(request, {"day"})

        def act():
            if self.state.advisories[advisory_id]["withdrawn_day"] is not None:
                raise ApiError(409, "withdrawn")
            effect = {"t": "withdraw", "advisory_id": advisory_id, "day": body["day"]}
            return 200, effect, lambda: {"advisory": self.state.advisory_view(advisory_id)}
        return self.idempotent(request, body, act)

    def accept(self, request: Request):
        caller = self.authorise(request, "team", "ops")
        body = self.start(request, {"deployment_id", "advisory_id", "until", "day"})
        deployment_id = need_id(body["deployment_id"], "deployment_id")
        advisory_id = need_id(body["advisory_id"], "advisory_id")
        need_int(body["until"], body["day"], None, "until")

        def act():
            self.visible(caller, deployment_id)
            if advisory_id not in self.state.exposures[deployment_id]:
                raise ApiError(409, "not_exposed")
            effect = {"t": "accept", "deployment_id": deployment_id, "advisory_id": advisory_id,
                      "until": body["until"], "day": body["day"]}
            return 201, effect, lambda: {"acceptance": {
                "deployment_id": deployment_id, "advisory_id": advisory_id,
                "from": body["day"], "until": body["until"]}}
        return self.idempotent(request, body, act)

    def get_advisory(self, request: Request, advisory_id: str):
        self.authorise(request, "ops")
        if advisory_id not in self.state.advisories:
            raise ApiError(404, "not_found")
        return 200, {"advisory": self.state.advisory_view(advisory_id)}

    # -- scanner and deployments --
    def scan(self, request: Request, deployment_id: str):
        self.authorise(request, "scanner")
        if deployment_id not in self.state.deployments:
            raise ApiError(404, "not_found")
        body = self.start(request, {"day", "packages"})
        if not isinstance(body["packages"], list):
            raise invalid("packages must be a list")
        running: dict[str, str] = {}
        for item in body["packages"]:
            need_object(item, {"package", "version"}, {"ecosystem"}, what="package entry")
            ecosystem = need_ecosystem(item)
            package = f"{ecosystem}/{need_package(item['package'])}"
            if package in running:
                raise invalid(f"package {package} listed twice")
            need_version(ecosystem, item["version"])
            running[package] = item["version"]

        def act():
            for package, v in running.items():
                if parse(split_key(package)[0], v) not in self.state.released.get(package, ()):
                    raise ApiError(409, "unknown_release", f"{package} {v} is not released")
            effect = {"t": "scan", "deployment_id": deployment_id, "packages": running,
                      "day": body["day"]}
            return 200, effect, lambda: {"deployment": self.state.deployment_view(deployment_id)}
        return self.idempotent(request, body, act, late=True)

    def change(self, request: Request, deployment_id: str):
        self.authorise(request, "ops")
        if deployment_id not in self.state.deployments:
            raise ApiError(404, "not_found")
        body = self.start(request, {"day"}, {"criticality", "windows"})
        if "criticality" not in body and "windows" not in body:
            raise invalid("a change needs criticality or windows")
        if "criticality" in body:
            need_int(body["criticality"], 1, 5, "criticality")
        if "windows" in body:
            need_windows(body["windows"])

        def act():
            effect = {"t": "change", "deployment_id": deployment_id, "day": body["day"],
                      **{k: body[k] for k in ("criticality", "windows") if k in body}}
            return 200, effect, lambda: {"deployment": self.state.deployment_view(deployment_id)}
        return self.idempotent(request, body, act)

    def get_deployment(self, request: Request, deployment_id: str):
        caller = self.authorise(request, "team", "ops")
        self.visible(caller, deployment_id)
        query = request.query
        if any(len(values) > 1 for values in query.values()):
            raise invalid("a query parameter is repeated")
        day = self.as_of(query)
        if day is None or day == self.state.highest:
            return 200, {"deployment": self.state.deployment_view(deployment_id)}
        return 200, {"deployment": self.state.deployment_view_at(deployment_id, day)}

    # -- exposures, plans, summary --
    def as_of(self, query: dict):
        """The `as_of` day of a read, or None (stage 3 "Reading the past")."""
        if "as_of" not in query:
            return None
        text = query["as_of"][0]
        if not re.fullmatch(r"[0-9]{1,9}", text) or \
                not self.state.floor <= int(text) <= self.state.highest:
            raise invalid("as_of must be a day from the first readable day to the highest")
        return int(text)

    def known(self, query: dict, day):
        """The `known` day of a read (stage 4 "Reading what was known"), or None; checked
        after `as_of`."""
        if "known" not in query:
            return None
        text = query["known"][0]
        if day is None or not re.fullmatch(r"[0-9]{1,9}", text) or \
                not max(day, self.state.settled) <= int(text) <= self.state.highest:
            raise invalid("known must be a day from as_of to the highest, with as_of")
        return None if int(text) == self.state.highest else int(text)

    def exposures(self, request: Request):
        caller = self.authorise(request, "team", "ops")
        query = request.query
        if any(len(values) > 1 for values in query.values()):
            raise invalid("a query parameter is repeated")
        only = query.get("deployment_id", [None])[0]
        if only is not None:
            self.visible(caller, only)
        limit = 100
        if "limit" in query:
            text = query["limit"][0]
            if not re.fullmatch(r"[0-9]{1,4}", text) or not 1 <= int(text) <= 500:
                raise invalid("limit must be an integer from 1 to 500")
            limit = int(text)
        ecosystem = query.get("ecosystem", [None])[0]
        if ecosystem is not None and ecosystem not in ECOSYSTEMS:
            raise invalid("ecosystem must be one of plain, wren, heron, crane")
        prefix = None if ecosystem is None else f"{ecosystem}/"
        after = None
        if "after" in query:
            parts = query["after"][0].split("/")
            if len(parts) != 2 or not all(IDENT.fullmatch(p) for p in parts):
                raise invalid("after must be <deployment_id>/<advisory_id>")
            after = (parts[0], parts[1])
        day = self.as_of(query)
        known = self.known(query, day)
        state = self.state
        team = caller[5:] if role(caller) == "team" else None
        if known is not None:
            low, strict = after, True
            if only is not None and (after is None or (only, "") > after):
                low, strict = (only, ""), False
            rows = state.known_rows(day, known, low, strict)
            view = lambda d, a, opened: state.known_view(d, a, opened, day, known)  # noqa: E731
        elif day is None or day == state.highest:
            order = state.open_order()
            start = 0 if after is None else bisect.bisect_right(order, after)
            if only is not None:
                start = max(start, bisect.bisect_left(order, (only, "")))
            rows = ((d, a, None) for d, a in itertools.islice(order, start, None))
            view = lambda d, a, _: state.exposure_view(d, a)  # noqa: E731
        else:
            keys = state.history(day)[1]
            start = 0 if after is None else bisect.bisect_right(keys, after)
            if only is not None:
                start = max(start, bisect.bisect_left(keys, (only, "")))
            rows = state.past(day, start)
            view = lambda d, a, opened: state.past_view(d, a, opened, day)  # noqa: E731
        deployments = state.deployments
        found, more = [], False
        for deployment_id, advisory_id, opened in rows:
            if only is not None and deployment_id != only:
                break
            if team is not None and deployments[deployment_id]["team_id"] != team:
                continue
            if prefix is not None and not state.package_of(advisory_id).startswith(prefix):
                continue
            if len(found) == limit:
                more = True
                break
            found.append(view(deployment_id, advisory_id, opened))
        return 200, {"exposures": found, "has_more": more}

    def yank(self, request: Request):
        self.authorise(request, "feed")
        body = self.start(request, {"package", "version", "day"}, {"ecosystem"})
        ecosystem = need_ecosystem(body)
        name = need_package(body["package"])
        key = need_version(ecosystem, body["version"])
        package = f"{ecosystem}/{name}"

        def act():
            released = self.state.released.get(package, {}).get(key)
            if released is None:
                raise ApiError(409, "unknown_release")
            if key in self.state.yanked.get(package, ()):
                raise ApiError(409, "already_yanked")
            effect = {"t": "yank", "package": package, "version": released, "day": body["day"]}
            return 200, effect, lambda: {"yank": {"ecosystem": ecosystem, "package": name,
                                                   "version": released, "day": body["day"]}}
        return self.idempotent(request, body, act)

    def freeze(self, request: Request):
        caller = self.authorise(request, "team", "ops")
        body = self.start(request, {"deployment_id", "from", "until", "day"})
        deployment_id = need_id(body["deployment_id"], "deployment_id")
        need_int(body["from"], body["day"], None, "from")
        need_int(body["until"], body["from"], None, "until")

        def act():
            self.visible(caller, deployment_id)
            effect = {"t": "freeze", "deployment_id": deployment_id, "from": body["from"],
                      "until": body["until"], "day": body["day"]}
            return 201, effect, lambda: {"freeze": {k: body[k] for k in
                                                    ("deployment_id", "from", "until", "day")}}
        return self.idempotent(request, body, act)

    def make_plan(self, request: Request):
        self.authorise(request, "ops")
        body = self.start(request, {"day", "slots"})
        need_int(body["slots"], 0, 1000, "slots")

        def act():
            day = body["day"]
            if day in self.state.plans:
                raise ApiError(409, "already_planned")
            upgrades = planner.plan(self.state, day, body["slots"])
            effect = {"t": "plan", "day": day, "slots": body["slots"], "upgrades": upgrades}
            return 201, effect, lambda: {"plan": {"day": day, "slots": body["slots"],
                                                  "upgrades": [dict(u) for u in upgrades]}}
        return self.idempotent(request, body, act)

    def summary(self, request: Request):
        self.authorise(request, "ops")
        query = request.query
        if any(len(values) > 1 for values in query.values()):
            raise invalid("a query parameter is repeated")
        state = self.state
        day = self.as_of(query)
        known = self.known(query, day)
        cut = None
        if known is not None:
            cut = state.known_state(day, known)[0]
            rows = state.known_rows(day, known)
            criticality = {d: state.setting_at(d, day)[0] for d in state.deployments}
        elif day is None or day == state.highest:
            if state.summary_now is not None:
                return 200, dict(state.summary_now)
            day = state.highest
            rows = ((d, a, opened) for d, held in state.exposures.items()
                    for a, (_, _, opened) in held.items())
            criticality = {d: row["criticality"] for d, row in state.deployments.items()}
        else:
            if day in state.summary_past:
                return 200, dict(state.summary_past[day])
            rows = state.past(day)
            criticality = {d: state.setting_at(d, day)[0] for d in state.deployments}
        count = overdue = exploited = risk = 0
        terms: dict = {}                       # advisory -> (severity, fix-by days, exploited)
        accepts = state.accepts
        for deployment_id, advisory_id, opened in rows:
            term = terms.get(advisory_id)
            if term is None:
                adv = state.advisories[advisory_id]
                severity = state.severity_on(advisory_id, day)
                term = terms[advisory_id] = (
                    severity, fix_by(0, severity),
                    adv["exploited_day"] is not None and adv["exploited_day"] <= day and
                    (cut is None or adv["flagged"] < cut))
            severity, band, flagged = term
            accepted = (deployment_id, advisory_id) in accepts and \
                state.accepted_until(deployment_id, advisory_id, day) is not None
            late = day > opened + band and not accepted
            count += 1
            overdue += late
            exploited += flagged
            if not accepted:
                risk += criticality[deployment_id] * severity * (10 if flagged else 1) * \
                    (5 if late else 1)
        body = {"day": day, "open_exposures": count, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}
        if known is not None:
            pass
        elif day == state.highest:
            state.summary_now = dict(body)
        else:
            if len(state.summary_past) >= 256:
                state.summary_past.clear()
            state.summary_past[day] = dict(body)
        return 200, body
