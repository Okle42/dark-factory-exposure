"""Checker's stage-1 spec checks (stage-1.md §3-§13), independent of the shipped sample.

  BASE_URL=http://127.0.0.1:PORT CONTAINER=<name> python -m pytest -q test_spec.py

POLICY14=1 also requires the exact §14 target where a check would otherwise accept any
closing version. CONTAINER names the running service container; the restart checks `docker kill` it and
`docker start` it again (disk kept, as §2 says). Without CONTAINER those checks fail.
"""
from __future__ import annotations

import os
import subprocess
import time
import uuid

import httpx
import pytest

URL = os.environ.get("BASE_URL", "http://127.0.0.1:8080").rstrip("/")
CONTAINER = os.environ.get("CONTAINER")
POLICY14 = os.environ.get("POLICY14") == "1"   # also require exact §14 targets
FEED, SCANNER, OPS = "feed-tok", "scanner-tok", "ops-tok"
T1, T2 = "team-tok-1", "team-tok-2"


def fleet():
    return {"teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0]},
                {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
                 "windows": [0, 1, 2, 3, 4, 5, 6]}],
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


C = httpx.Client(base_url=URL, timeout=10)


def reset(body=None):
    return C.post("/_test/reset", json=fleet() if body is None else body)


def get(path, token=OPS, **params):
    return C.get(path, params=params, headers={"Authorization": f"Bearer {token}"} if token else {})


def post(path, body, token, key=None, raw=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if key is not False:
        headers["Idempotency-Key"] = uuid.uuid4().hex if key is None else key
    if raw is not None:
        return C.post(path, content=raw, headers={**headers, "Content-Type": "application/json"})
    return C.post(path, json=body, headers=headers)


def code(resp):
    try:
        return resp.status_code, resp.json()["error"]["code"]
    except Exception:  # noqa: BLE001
        return resp.status_code, None


def ok(resp, status):
    assert resp.status_code == status, f"{resp.status_code} {resp.text[:300]}"
    return resp.json() if resp.content else None


def restart():
    assert CONTAINER, "set CONTAINER to the service container to run restart checks"
    subprocess.run(["docker", "kill", CONTAINER], check=True, capture_output=True)
    subprocess.run(["docker", "start", CONTAINER], check=True, capture_output=True)
    global C
    C.close()
    C = httpx.Client(base_url=URL, timeout=10)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if C.get("/health", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    pytest.fail("no /health within 60 s of restart")


def libz(day=0):
    for v in ("1.0.0", "1.1.0", "1.2.0", "1.10.0"):
        ok(post("/releases", {"package": "libz", "version": v, "day": day}, FEED), 201)
    ok(post("/advisories", {"advisory_id": "A1", "package": "libz",
                            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                            "severity": 75, "likelihood": 100, "day": day}, FEED), 201)
    ok(post("/deployments/d1/scans", {"day": day, "packages": [
        {"package": "libz", "version": "1.0.0"}]}, SCANNER), 200)


@pytest.fixture(autouse=True)
def fresh():
    assert reset().status_code == 204


# ---- §4 reset -----------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    lambda b: b.pop("ops_token"),
    lambda b: b.update(extra=1),
    lambda b: b["deployments"][0].update(criticality=6),
    lambda b: b["deployments"][0].update(criticality=0),
    lambda b: b["deployments"][0].update(windows=[]),
    lambda b: b["deployments"][0].update(windows=[1, 1]),
    lambda b: b["deployments"][0].update(windows=[7]),
    lambda b: b["deployments"][0].update(team_id="nope"),
    lambda b: b["deployments"][1].update(deployment_id="d1"),
    lambda b: b["teams"][1].update(token=T1),
    lambda b: b["teams"][0].update(token=""),
    lambda b: b["teams"][0].update(extra="x"),
    lambda b: b.update(feed_token=OPS),
    lambda b: b["deployments"][0].update(criticality="3"),
    lambda b: b["deployments"][0].update(criticality=True),
])
def test_invalid_reset_is_422_and_changes_nothing(bad):
    libz()
    body = fleet()
    bad(body)
    assert code(reset(body)) == (422, "validation_failed")
    assert len(ok(get("/exposures"), 200)["exposures"]) == 1


def test_reset_clears_state_and_day():
    libz(day=5)
    ok(reset(), 204)
    assert ok(get("/exposures"), 200)["exposures"] == []
    assert ok(get("/summary"), 200)["day"] == 0
    ok(post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}, FEED), 201)


# ---- §5 auth and check order --------------------------------------------------------------

def test_auth_401_403_404():
    libz()
    assert code(get("/summary", token=None)) == (401, "unauthenticated")
    assert code(get("/summary", token="nope")) == (401, "unauthenticated")
    assert code(get("/summary", token=FEED)) == (403, "forbidden")
    assert code(get("/summary", token=T1)) == (403, "forbidden")
    assert code(post("/plans", {"day": 0, "slots": 1}, SCANNER)) == (403, "forbidden")
    assert code(post("/releases", {"package": "x", "version": "1.0.0", "day": 0}, OPS)) \
        == (403, "forbidden")
    assert code(get("/deployments/d2", token=T1)) == (404, "not_found")
    assert code(get("/deployments/zz", token=T1)) == (404, "not_found")
    ok(get("/deployments/d1", token=T1), 200)
    assert code(get("/exposures", token=T1, deployment_id="d2")) == (404, "not_found")
    assert code(get("/advisories/A1", token=T1)) == (403, "forbidden")
    assert code(get("/advisories/NOPE")) == (404, "not_found")


def test_check_order():
    libz(day=3)
    # token before permission before path before body
    assert code(post("/deployments/zz/scans", {"bad": 1}, "nope")) == (401, "unauthenticated")
    assert code(post("/deployments/zz/scans", {"bad": 1}, FEED)) == (403, "forbidden")
    assert code(post("/deployments/zz/scans", {"bad": 1}, SCANNER)) == (404, "not_found")
    # body before stale_time
    assert code(post("/deployments/d1/scans", {"day": 0, "packages": 1}, SCANNER)) \
        == (422, "validation_failed")
    # missing key is a body-level 422, before stale
    assert code(post("/releases", {"package": "q", "version": "1.0.0", "day": 0}, FEED,
                     key=False)) == (422, "validation_failed")
    # stale before state
    assert code(post("/releases", {"package": "libz", "version": "1.0.0", "day": 1}, FEED)) \
        == (409, "stale_time")
    assert code(post("/advisories/NOPE/exploited", {"day": 1}, FEED)) == (404, "not_found")


def test_error_shape():
    r = get("/summary", token=None)
    body = r.json()
    assert set(body) == {"error"} and isinstance(body["error"]["message"], str)


def test_tokens():
    ok(post("/tokens", {"role": "feed", "token": "feed-2", "day": 0}, OPS), 200)
    assert code(post("/releases", {"package": "a", "version": "1.0.0", "day": 0}, FEED)) \
        == (401, "unauthenticated")
    ok(post("/releases", {"package": "a", "version": "1.0.0", "day": 0}, "feed-2"), 201)
    r = ok(post("/tokens", {"team_id": "t1", "token": "t1-new", "day": 1}, OPS), 200)
    assert r == {"token": {"team_id": "t1", "day": 1}}
    ok(get("/deployments/d1", token="t1-new"), 200)
    assert code(get("/deployments/d1", token=T1))[0] == 401
    for taken in (FEED, T1, "t1-new", OPS, SCANNER):
        assert code(post("/tokens", {"role": "scanner", "token": taken, "day": 1}, OPS)) \
            == (409, "token_taken")
    assert code(post("/tokens", {"team_id": "zz", "token": "q", "day": 1}, OPS)) \
        == (404, "not_found")
    for body in ({"role": "feed", "team_id": "t1", "token": "q", "day": 1},
                 {"token": "q", "day": 1}, {"role": "ops", "token": "q", "day": 1},
                 {"role": "feed", "token": "q", "day": 1, "x": 1}):
        assert code(post("/tokens", body, OPS)) == (422, "validation_failed"), body


# ---- §3 versions, §6 releases, §7 advisories ----------------------------------------------

@pytest.mark.parametrize("v", ["1.0", "01.0.0", "1.0.0.0", "1.0.-1", "1.0.0 ", "a.b.c",
                               "1234567890.0.0", "", "1.0.0-rc1", "+1.0.0"])
def test_bad_versions(v):
    assert code(post("/releases", {"package": "libz", "version": v, "day": 0}, FEED)) \
        == (422, "validation_failed")


def test_release_rules():
    ok(post("/releases", {"package": "libz", "version": "999999999.0.0", "day": 0}, FEED), 201)
    assert code(post("/releases", {"package": "libz", "version": "999999999.0.0", "day": 0},
                     FEED)) == (409, "already_released")
    for name in ("Libz", "-a", "a" * 65, "a_b", ""):
        assert code(post("/releases", {"package": name, "version": "1.0.0", "day": 0}, FEED)) \
            == (422, "validation_failed"), name
    assert code(post("/releases", {"package": "a", "version": "1.0.0", "day": -1}, FEED)) \
        == (422, "validation_failed")
    assert code(post("/releases", {"package": "a", "version": "1.0.0", "day": 1.5}, FEED)) \
        == (422, "validation_failed")


def test_advisory_rules():
    a = {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None,
                                                             "fixed": None}],
         "severity": 100, "likelihood": 1000, "day": 0}
    got = ok(post("/advisories", a, FEED), 201)["advisory"]
    assert got["published_day"] == 0 and got["exploited_day"] is None
    assert code(post("/advisories", a, FEED)) == (409, "already_exists")
    for patch in ({"ranges": []}, {"ranges": [{"introduced": None, "fixed": None}] * 11},
                  {"severity": 101}, {"likelihood": 1001}, {"severity": -1},
                  {"ranges": [{"introduced": "1.2.0", "fixed": "1.2.0"}]},
                  {"ranges": [{"introduced": "1.3.0", "fixed": "1.2.0"}]},
                  {"ranges": [{"introduced": "1.0.0"}]},
                  {"ranges": [{"introduced": "1.0.0", "fixed": None, "x": 1}]},
                  {"advisory_id": "A 2"}):
        assert code(post("/advisories", {**a, "advisory_id": "A2", **patch}, FEED)) \
            == (422, "validation_failed"), patch
    ok(post("/advisories/A1/exploited", {"day": 2}, FEED), 200)
    assert code(post("/advisories/A1/exploited", {"day": 2}, FEED)) == (409, "already_exploited")
    assert ok(get("/advisories/A1"), 200)["advisory"]["exploited_day"] == 2


# ---- §8 scans, deployments, changes -------------------------------------------------------

def test_scans_and_deployment_record():
    assert ok(get("/deployments/d1"), 200)["deployment"]["last_scan_day"] is None
    ok(post("/releases", {"package": "b", "version": "1.0.0", "day": 0}, FEED), 201)
    ok(post("/releases", {"package": "a", "version": "1.0.0", "day": 0}, FEED), 201)
    assert code(post("/deployments/d1/scans", {"day": 1, "packages": [
        {"package": "a", "version": "1.0.0"}, {"package": "a", "version": "1.0.0"}]},
        SCANNER)) == (422, "validation_failed")
    assert code(post("/deployments/d1/scans", {"day": 1, "packages": [
        {"package": "a", "version": "2.0.0"}]}, SCANNER)) == (409, "unknown_release")
    d = ok(post("/deployments/d1/scans", {"day": 2, "packages": [
        {"package": "b", "version": "1.0.0"}, {"package": "a", "version": "1.0.0"}]},
        SCANNER), 200)["deployment"]
    assert [p["package"] for p in d["packages"]] == ["a", "b"] and d["last_scan_day"] == 2
    d = ok(post("/deployments/d1/scans", {"day": 3, "packages": []}, SCANNER), 200)["deployment"]
    assert d["packages"] == [] and d["last_scan_day"] == 3


def test_changes_validation_and_effect():
    libz(day=0)
    assert code(post("/deployments/d1/changes", {"day": 1}, OPS)) == (422, "validation_failed")
    assert code(post("/deployments/d1/changes", {"day": 1, "windows": []}, OPS)) \
        == (422, "validation_failed")
    assert code(post("/deployments/zz/changes", {"day": 1, "criticality": 2}, OPS)) \
        == (404, "not_found")
    before = ok(get("/exposures"), 200)["exposures"][0]["fix_by"]
    d = ok(post("/deployments/d1/changes", {"day": 4, "criticality": 5, "windows": [1]},
                OPS), 200)["deployment"]
    assert d["criticality"] == 5 and d["windows"] == [1]
    assert ok(get("/exposures"), 200)["exposures"][0]["fix_by"] == before == 30
    assert ok(get("/summary"), 200)["risk"] == 5 * 75
    # day 4 is not in d1's new windows ([1]); 4 mod 7 = 4
    assert ok(post("/plans", {"day": 4, "slots": 5}, OPS), 201)["plan"]["upgrades"] == []
    up = ok(post("/plans", {"day": 8, "slots": 5}, OPS), 201)["plan"]["upgrades"]
    # rule 3/4: one upgrade of d1 libz to a released version outside A1's range
    assert [(u["deployment_id"], u["package"]) for u in up] == [("d1", "libz")]
    assert up[0]["version"] in (("1.2.0",) if POLICY14 else ("1.2.0", "1.10.0"))


# ---- §3 stale_time ------------------------------------------------------------------------

def test_stale_refusal_does_not_raise_day():
    ok(post("/releases", {"package": "a", "version": "1.0.0", "day": 5}, FEED), 201)
    assert code(post("/releases", {"package": "a", "version": "1.1.0", "day": 4}, FEED)) \
        == (409, "stale_time")
    # a refusal on a higher day must not raise the day
    assert code(post("/releases", {"package": "a", "version": "1.0.0", "day": 9}, FEED)) \
        == (409, "already_released")
    assert code(post("/plans", {"day": 9, "slots": 2000}, OPS))[0] == 422
    assert ok(get("/summary"), 200)["day"] == 5
    ok(post("/releases", {"package": "a", "version": "1.1.0", "day": 6}, FEED), 201)
    assert ok(get("/summary"), 200)["day"] == 6


# ---- §9 exposures -------------------------------------------------------------------------

def test_exposure_lifecycle_fix_by_and_overdue():
    libz(day=0)
    e = ok(get("/exposures"), 200)["exposures"]
    assert [(x["deployment_id"], x["advisory_id"], x["version"], x["opened_day"], x["fix_by"])
            for x in e] == [("d1", "A1", "1.0.0", 0, 30)]
    # version change within the range keeps the exposure and its fix_by
    ok(post("/deployments/d1/scans", {"day": 31, "packages": [
        {"package": "libz", "version": "1.1.0"}]}, SCANNER), 200)
    e = ok(get("/exposures"), 200)["exposures"]
    assert e[0]["version"] == "1.1.0" and e[0]["opened_day"] == 0 and e[0]["overdue"] is True
    assert ok(get("/summary"), 200)["risk"] == 3 * 75 * 5
    # out and back in: a new exposure
    ok(post("/deployments/d1/scans", {"day": 32, "packages": [
        {"package": "libz", "version": "1.10.0"}]}, SCANNER), 200)
    assert ok(get("/exposures"), 200)["exposures"] == []
    ok(post("/deployments/d1/scans", {"day": 33, "packages": [
        {"package": "libz", "version": "1.0.0"}]}, SCANNER), 200)
    e = ok(get("/exposures"), 200)["exposures"][0]
    assert (e["opened_day"], e["fix_by"], e["overdue"]) == (33, 63, False)


def test_publication_opens_and_bands():
    ok(post("/releases", {"package": "p", "version": "1.0.0", "day": 0}, FEED), 201)
    ok(post("/deployments/d3/scans", {"day": 0, "packages": [
        {"package": "p", "version": "1.0.0"}]}, SCANNER), 200)
    for aid, sev in (("S90", 90), ("S89", 89), ("S70", 70), ("S69", 69), ("S40", 40),
                     ("S39", 39), ("S0", 0)):
        ok(post("/advisories", {"advisory_id": aid, "package": "p",
                                "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                "severity": sev, "likelihood": 0, "day": 2}, FEED), 201)
    e = {x["advisory_id"]: x["fix_by"] for x in ok(get("/exposures"), 200)["exposures"]}
    assert e == {"S90": 9, "S89": 32, "S70": 32, "S69": 92, "S40": 92, "S39": 182, "S0": 182}


def test_exposure_paging_and_filters():
    ok(post("/releases", {"package": "p", "version": "1.0.0", "day": 0}, FEED), 201)
    for d in ("d1", "d2", "d3"):
        ok(post(f"/deployments/{d}/scans", {"day": 0, "packages": [
            {"package": "p", "version": "1.0.0"}]}, SCANNER), 200)
    for i in range(5):
        ok(post("/advisories", {"advisory_id": f"B{i}", "package": "p",
                                "ranges": [{"introduced": None, "fixed": None}],
                                "severity": 10, "likelihood": 0, "day": 0}, FEED), 201)
    allx = ok(get("/exposures"), 200)
    keys = [f"{x['deployment_id']}/{x['advisory_id']}" for x in allx["exposures"]]
    assert len(keys) == 15 and keys == sorted(keys) and allx["has_more"] is False
    p1 = ok(get("/exposures", limit=4), 200)
    assert len(p1["exposures"]) == 4 and p1["has_more"] is True
    p2 = ok(get("/exposures", limit=500, after=keys[3]), 200)
    assert [f"{x['deployment_id']}/{x['advisory_id']}" for x in p2["exposures"]] == keys[4:]
    assert ok(get("/exposures", after="d1/ZZZ"), 200)["exposures"][0]["deployment_id"] == "d2"
    assert len(ok(get("/exposures", deployment_id="d2"), 200)["exposures"]) == 5
    assert {x["deployment_id"] for x in ok(get("/exposures", token=T1), 200)["exposures"]} \
        == {"d1", "d3"}
    for bad in ({"limit": 0}, {"limit": 501}, {"limit": "x"}, {"after": "d1"},
                {"after": "d1/B1/x"}, {"after": "/B1"}):
        assert code(get("/exposures", **bad)) == (422, "validation_failed"), bad
    assert code(get("/exposures", deployment_id="zz")) == (404, "not_found")


# ---- §10 plans, §11 summary ---------------------------------------------------------------

def test_plan_rules_and_14_order():
    ok(post("/releases", {"package": "p", "version": "1.0.0", "day": 0}, FEED), 201)
    ok(post("/releases", {"package": "p", "version": "1.5.0", "day": 0}, FEED), 201)
    ok(post("/releases", {"package": "p", "version": "2.0.0", "day": 0}, FEED), 201)
    for d in ("d1", "d2", "d3"):
        ok(post(f"/deployments/{d}/scans", {"day": 0, "packages": [
            {"package": "p", "version": "1.0.0"}]}, SCANNER), 200)
    ok(post("/advisories", {"advisory_id": "X", "package": "p",
                            "ranges": [{"introduced": None, "fixed": "1.5.0"}],
                            "severity": 50, "likelihood": 0, "day": 0}, FEED), 201)
    ok(post("/advisories", {"advisory_id": "Y", "package": "p",
                            "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                            "severity": 60, "likelihood": 0, "day": 0}, FEED), 201)
    # day 1: only d3 windowed. Y (1*60) ranks first -> 2.0.0; X same pkg -> skipped
    up = ok(post("/plans", {"day": 1, "slots": 5}, OPS), 201)["plan"]
    assert up["day"] == 1 and up["slots"] == 5
    assert [(u["deployment_id"], u["package"], u["version"]) for u in up["upgrades"]] \
        == [("d3", "p", "2.0.0")]
    assert code(post("/plans", {"day": 1, "slots": 5}, OPS)) == (409, "already_planned")
    # a plan changes nothing that runs
    assert len(ok(get("/exposures"), 200)["exposures"]) == 6
    # day 7 (mod 0): all windowed; d2 (crit 5) first, then d1 (3), then d3 (1)
    up = ok(post("/plans", {"day": 7, "slots": 2}, OPS), 201)["plan"]["upgrades"]
    assert [(u["deployment_id"], u["version"]) for u in up] == [("d2", "2.0.0"), ("d1", "2.0.0")]
    ok(post("/plans", {"day": 8, "slots": 0}, OPS), 201)
    for bad in ({"day": 9, "slots": 1001}, {"day": 9, "slots": -1}, {"day": 9},
                {"day": 9, "slots": 1, "x": 1}):
        assert code(post("/plans", bad, OPS)) == (422, "validation_failed"), bad


def test_summary_counts():
    libz(day=0)
    ok(post("/advisories/A1/exploited", {"day": 40}, FEED), 200)
    s = ok(get("/summary"), 200)
    assert s == {**s, "day": 40, "open_exposures": 1, "overdue": 1, "exploited_open": 1,
                 "risk": 3 * 75 * 10 * 5}


# ---- §12 idempotency ----------------------------------------------------------------------

def test_idempotent_replay_including_refusals_and_before_stale():
    body = {"package": "a", "version": "1.0.0", "day": 3}
    first = post("/releases", body, FEED, key="k1")
    assert first.status_code == 201
    again = post("/releases", body, FEED, key="k1")
    assert (again.status_code, again.json()) == (201, first.json())
    refused = post("/releases", body, FEED, key="k2")
    assert code(refused) == (409, "already_released")
    assert post("/releases", body, FEED, key="k2").json() == refused.json()
    ok(post("/releases", {"package": "a", "version": "1.1.0", "day": 9}, FEED), 201)
    # before stale_time
    again = post("/releases", body, FEED, key="k1")
    assert (again.status_code, again.json()) == (201, first.json())
    assert code(post("/releases", {**body, "version": "1.2.0"}, FEED, key="k1")) \
        == (409, "idempotency_key_reuse")
    ok(post("/advisories", {"advisory_id": "Q", "package": "a", "ranges": [
        {"introduced": None, "fixed": None}], "severity": 1, "likelihood": 0, "day": 9}, FEED),
       201)
    assert code(post("/advisories/Q/exploited", {"day": 9}, FEED, key="k1")) \
        == (409, "idempotency_key_reuse")
    assert ok(get("/advisories/Q"), 200)["advisory"]["exploited_day"] is None
    # scoped to the caller, survives token change; other caller same key is independent
    ok(post("/tokens", {"role": "feed", "token": "feed-9", "day": 9}, OPS), 200)
    again = post("/releases", body, "feed-9", key="k1")
    assert (again.status_code, again.json()) == (201, first.json())
    p = post("/plans", {"day": 9, "slots": 1}, OPS, key="k1")
    assert p.status_code == 201
    assert code(post("/releases", {"package": "a", "version": "3.0.0", "day": 9}, "feed-9", key="")) \
        == (422, "validation_failed")
    assert code(post("/releases", {"package": "a", "version": "3.0.0", "day": 9}, "feed-9",
                     key="k" * 201)) == (422, "validation_failed")
    ok(post("/releases", {"package": "a", "version": "3.0.0", "day": 9}, "feed-9",
            key="k" * 200), 201)


def test_plan_replay_no_second_plan():
    libz()
    first = post("/plans", {"day": 0, "slots": 3}, OPS, key="pk")
    again = post("/plans", {"day": 0, "slots": 3}, OPS, key="pk")
    assert first.status_code == 201 and (again.status_code, again.json()) == (201, first.json())


# ---- §2/§12 restart -----------------------------------------------------------------------

def test_state_and_keys_survive_sigkill():
    libz(day=2)
    first = post("/releases", {"package": "q", "version": "1.0.0", "day": 4}, FEED, key="rk")
    plan = post("/plans", {"day": 4, "slots": 1}, OPS, key="pk")
    ok(post("/tokens", {"team_id": "t1", "token": "t1-z", "day": 4}, OPS), 200)
    ok(post("/deployments/d2/changes", {"day": 4, "criticality": 1}, OPS), 200)
    exp_before = ok(get("/exposures"), 200)
    sum_before = ok(get("/summary"), 200)
    restart()
    assert ok(get("/exposures"), 200) == exp_before
    assert ok(get("/summary"), 200) == sum_before
    assert ok(get("/deployments/d2"), 200)["deployment"]["criticality"] == 1
    ok(get("/deployments/d1", token="t1-z"), 200)
    assert code(get("/deployments/d1", token=T1))[0] == 401
    again = post("/releases", {"package": "q", "version": "1.0.0", "day": 4}, FEED, key="rk")
    assert (again.status_code, again.json()) == (201, first.json())
    again = post("/plans", {"day": 4, "slots": 1}, OPS, key="pk")
    assert (again.status_code, again.json()) == (201, plan.json())
    assert code(post("/plans", {"day": 4, "slots": 1}, OPS)) == (409, "already_planned")
    assert code(post("/releases", {"package": "q", "version": "1.1.0", "day": 3}, FEED)) \
        == (409, "stale_time")


# ---- §13 export / import ------------------------------------------------------------------

def test_export_reset_import_equivalence():
    libz(day=1)
    first = post("/releases", {"package": "q", "version": "1.0.0", "day": 2}, FEED, key="ek")
    ok(post("/plans", {"day": 2, "slots": 1}, OPS), 201)
    ok(post("/tokens", {"role": "scanner", "token": "scan-2", "day": 2}, OPS), 200)
    doc = C.get("/_test/export")
    assert doc.status_code == 200
    doc = doc.json()
    snap = (ok(get("/exposures"), 200), ok(get("/summary"), 200),
            ok(get("/deployments/d1"), 200), ok(get("/advisories/A1"), 200))
    ok(reset(), 204)
    assert ok(C.post("/_test/import", json=doc), 204) is None
    assert (ok(get("/exposures"), 200), ok(get("/summary"), 200),
            ok(get("/deployments/d1"), 200), ok(get("/advisories/A1"), 200)) == snap
    again = post("/releases", {"package": "q", "version": "1.0.0", "day": 2}, FEED, key="ek")
    assert (again.status_code, again.json()) == (201, first.json())
    assert code(post("/plans", {"day": 2, "slots": 1}, OPS)) == (409, "already_planned")
    assert code(post("/deployments/d1/scans", {"day": 2, "packages": []}, SCANNER))[0] == 401
    ok(post("/deployments/d1/scans", {"day": 2, "packages": []}, "scan-2"), 200)


@pytest.mark.parametrize("foreign", [{}, [], {"teams": []}, "x", {"version": 1, "state": {}}])
def test_foreign_import_is_422_and_changes_nothing(foreign):
    libz()
    before = ok(get("/exposures"), 200)
    assert code(C.post("/_test/import", json=foreign)) == (422, "validation_failed")
    assert ok(get("/exposures"), 200) == before


def test_import_of_tampered_export_is_422():
    libz()
    doc = C.get("/_test/export").json()
    before = ok(get("/exposures"), 200)
    if isinstance(doc, dict):
        doc = {**doc, "unexpected_field": 1}
    else:
        doc = {"wrapped": doc}
    assert code(C.post("/_test/import", json=doc))[0] == 422
    assert ok(get("/exposures"), 200) == before


def test_malformed_json_body():
    assert code(post("/releases", None, FEED, raw=b"{not json")) == (422, "validation_failed")
    assert code(post("/releases", None, FEED, raw=b"[]")) == (422, "validation_failed")
