"""The Exposure service: validation, callers, state and its changes (spec stage 1).

`Service.handle` takes one HTTP request and returns (status, payload). Requests are checked
in the order of spec §4: token, permission, path ids, body, repeated key (§12), stale_time
(§3), then the state the request needs. Every state change is an *effect*: a small dict that
`State.apply` carries out and that the journal stores, so a restart replays the same effects.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
from urllib.parse import parse_qs

from store import Store

VERSION = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
FORMAT = "exposure-service-export/1"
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

class State:  # pylint: disable=too-many-instance-attributes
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
        }
        text = canonical(state)
        return {"format": FORMAT, "state": state,
                "signature": hmac.new(SIGNING, text.encode(), hashlib.sha256).hexdigest()}

    @classmethod
    def from_doc(cls, doc) -> "State":
        """The state a document describes; ValueError for a document this service did not
        produce."""
        if not isinstance(doc, dict) or doc.get("format") != FORMAT or set(doc) != \
                {"format", "state", "signature"} or not isinstance(doc["signature"], str):
            raise ValueError("not an export of this service")
        state = doc["state"]
        want = hmac.new(SIGNING, canonical(state).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, doc["signature"]):
            raise ValueError("signature does not match")
        made = cls()
        made.highest = state["highest"]
        made.teams = {t: {"team_id": t} for t in state["teams"]}
        made.held = dict(state["held"])
        made.tokens = {token: caller for caller, token in made.held.items()}
        made.used = set(state["used"])
        made.deployments = state["deployments"]
        made.idem = {(c, k): rec for c, k, *rec in state["idem"]}
        made.token_log = state["token_log"]
        return made

    @classmethod
    def from_reset(cls, body: dict) -> "State":
        made = cls()
        for team in body["teams"]:
            made.teams[team["team_id"]] = {"team_id": team["team_id"]}
            made.held[f"team:{team['team_id']}"] = team["token"]
        for role in ("feed", "scanner", "ops"):
            made.held[role] = body[f"{role}_token"]
        made.tokens = {token: caller for caller, token in made.held.items()}
        made.used = set(made.tokens)
        for row in body["deployments"]:
            made.deployments[row["deployment_id"]] = {
                "deployment_id": row["deployment_id"], "team_id": row["team_id"],
                "criticality": row["criticality"], "windows": list(row["windows"]),
                "packages": {}, "last_scan_day": None}
        return made

    # -- effects --
    def apply(self, effect: dict) -> None:
        kind = effect["t"]
        getattr(self, f"apply_{kind}")(effect)
        if "day" in effect:
            self.highest = max(self.highest, effect["day"])

    def apply_token(self, effect: dict) -> None:
        caller, token = effect["caller"], effect["token"]
        old = self.held.get(caller)
        if old is not None:
            self.tokens.pop(old, None)
        self.held[caller] = token
        self.tokens[token] = caller
        self.used.add(token)
        self.token_log.append([effect["day"], caller])

    # -- reads --
    def deployment_view(self, deployment_id: str) -> dict:
        row = self.deployments[deployment_id]
        return {"deployment_id": deployment_id, "team_id": row["team_id"],
                "criticality": row["criticality"], "windows": list(row["windows"]),
                "packages": [{"package": p, "version": v}
                             for p, v in sorted(row["packages"].items())],
                "last_scan_day": row["last_scan_day"]}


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


class Service:
    """Routes, checks and carries out requests under one lock; journals every change."""

    def __init__(self, data_dir: str):
        self.lock = threading.Lock()
        self.store = Store(data_dir)
        doc, entries = self.store.load()
        self.state = State.from_doc(doc) if doc is not None else State()
        for entry in entries:
            self.replay(entry)
        self.store.snapshot(self.state.to_doc())
        self.routes = [
            ("GET", re.compile(r"/health"), self.health),
            ("POST", re.compile(r"/_test/reset"), self.reset),
            ("POST", re.compile(r"/tokens"), self.new_token),
            ("GET", re.compile(r"/deployments/([^/]+)"), self.get_deployment),
        ]

    # -- plumbing --
    def handle(self, method: str, path: str, query: str, headers, raw: bytes):
        request = Request(method, path, query, headers, raw)
        matched = False
        for verb, pattern, handler in self.routes:
            found = pattern.fullmatch(path)
            if found:
                matched = True
                if verb == method:
                    try:
                        with self.lock:
                            return handler(request, *found.groups())
                    except ApiError as err:
                        return err.status, error_body(err)
        if matched:
            return 405, error_body(ApiError(405, "method_not_allowed"))
        return 404, error_body(ApiError(404, "not_found"))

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

    def body(self, request: Request):
        if not request.raw:
            raise invalid("body is required")
        return parse_json(request.raw)

    def idempotent(self, request: Request, body: dict, act):
        """§12 and §3 around a validated change: replay a repeated key, refuse a stale day,
        otherwise run `act()` -> (status, payload, effect or None) and journal it."""
        key = request.headers.get("Idempotency-Key")
        caller = request.caller
        canon = canonical(body)
        record = self.state.idem.get((caller, key))
        if record is not None:
            if record[0] != request.path or record[1] != canon:
                raise ApiError(409, "idempotency_key_reuse")
            return record[2], record[3]
        effect = None
        if body["day"] < self.state.highest:
            status, payload = 409, error_body(ApiError(409, "stale_time"))
        else:
            try:
                status, effect, respond = act()
                self.state.apply(effect)
                payload = respond()
            except ApiError as err:
                status, payload, effect = err.status, error_body(err), None
        entry = {"i": [caller, key, request.path, canon, status, payload], "e": effect}
        self.state.idem[(caller, key)] = [request.path, canon, status, payload]
        self.store.append(entry)
        return status, payload

    def need_key(self, request: Request) -> None:
        key = request.headers.get("Idempotency-Key")
        if key is None or not 1 <= len(key) <= 200:
            raise invalid("Idempotency-Key must be 1 to 200 characters")

    def replay(self, entry: dict) -> None:
        caller, key, path, canon, status, payload = entry["i"]
        if entry["e"] is not None:
            self.state.apply(entry["e"])
        self.state.idem[(caller, key)] = [path, canon, status, payload]

    # -- endpoints --
    def health(self, request: Request):
        del request
        return 200, {"status": "ok"}

    def reset(self, request: Request):
        body = validate_reset(self.body(request))
        state = State.from_reset(body)
        self.store.snapshot(state.to_doc())
        self.state = state
        return 204, None

    def new_token(self, request: Request):
        self.authorise(request, "ops")
        self.need_key(request)
        body = self.body(request)
        need_object(body, {"token", "day"}, {"role", "team_id"})
        need_day(body)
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

    def get_deployment(self, request: Request, deployment_id: str):
        caller = self.authorise(request, "team", "ops")
        self.visible(caller, deployment_id)
        return 200, {"deployment": self.state.deployment_view(deployment_id)}

    def visible(self, caller: str, deployment_id: str) -> None:
        row = self.state.deployments.get(deployment_id)
        if row is None or (role(caller) == "team" and caller != f"team:{row['team_id']}"):
            raise ApiError(404, "not_found")
