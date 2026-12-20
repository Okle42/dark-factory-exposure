"""Checker's stage-3 spec checks (stage-3.md): `requires` on releases and `via` on exposures
(WI-8), rules 3 and 4 with requirements and the starting policy's choices (WI-9), `as_of`
reads of the past and the stage-2 import's as_of floor (WI-10). Select one part with
`-k wi8`, `-k wi9` or `-k wi10`.

  BASE_URL=http://127.0.0.1:PORT CONTAINER=<name> python -m pytest -q test_spec3.py

Also run the earlier suites against the stage-3 service:
  ../../stage-1/checks/test_spec.py, and ../../stage-2/checks/test_spec2.py with
  --deselect test_spec2.py::test_records_carry_ecosystem_and_default_plain (its exact
  release record predates stage 3's `"requires": []`; test_wi8_record_shows_requires is
  that check as stage 3 states it).
POLICY=1 also requires the starting policy's exact choices (tie rules T1-T5 in quarters.py).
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
POLICY = os.environ.get("POLICY") == "1"
FEED, SCANNER, OPS = "feed-tok", "scanner-tok", "ops-tok"
T1, T2 = "team-tok-1", "team-tok-2"
ALLWEEK = [0, 1, 2, 3, 4, 5, 6]
ALL = [{"introduced": None, "fixed": None}]


def fleet():
    return {"teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
            "deployments": [
                {"deployment_id": f"d{i}", "team_id": "t1" if i % 2 else "t2",
                 "criticality": 1 + i % 5, "windows": ALLWEEK} for i in range(1, 6)],
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


C = httpx.Client(base_url=URL, timeout=20)


def get(path, token=OPS, **params):
    return C.get(path, params=params, headers={"Authorization": f"Bearer {token}"})


def post(path, body, token, key=None):
    return C.post(path, json=body, headers={"Authorization": f"Bearer {token}",
                                            "Idempotency-Key": key or uuid.uuid4().hex})


def code(resp):
    try:
        return resp.status_code, resp.json()["error"]["code"]
    except Exception:  # noqa: BLE001
        return resp.status_code, None


def ok(resp, status):
    assert resp.status_code == status, f"{resp.status_code} {resp.text[:300]}"
    return resp.json() if resp.content else None


def R(pkg, introduced=None, fixed=None):
    return {"package": pkg, "range": {"introduced": introduced, "fixed": fixed}}


def release(pkg, v, requires=None, eco="wren", day=0, key=None):
    body = {"ecosystem": eco, "package": pkg, "version": v, "day": day}
    if requires is not None:
        body["requires"] = requires
    return post("/releases", body, FEED, key=key)


def rel(pkg, v, *requires, eco="wren", day=0):
    return ok(release(pkg, v, list(requires), eco=eco, day=day), 201)["release"]


def adv(aid, pkg, ranges=None, sev=50, day=0, eco="wren"):
    return ok(post("/advisories", {"advisory_id": aid, "ecosystem": eco, "package": pkg,
                                   "ranges": ranges or ALL, "severity": sev, "likelihood": 0,
                                   "day": day}, FEED), 201)


def scan(dep, entries, day=0, eco="wren"):
    return ok(post(f"/deployments/{dep}/scans", {"day": day, "packages": [
        {"ecosystem": eco, "package": p, "version": v} for p, v in entries]}, SCANNER), 200)


def exposures(**params):
    return ok(get("/exposures", limit=500, **params), 200)["exposures"]


def via(dep="d1"):
    return {e["package"]: e["via"] for e in exposures(deployment_id=dep)}


def plan(day, slots):
    return ok(post("/plans", {"day": day, "slots": slots}, OPS), 201)["plan"]


def moves(p):
    return sorted((u["deployment_id"], u["package"], u["version"]) for u in p["upgrades"])


@pytest.fixture(autouse=True)
def fresh():
    assert C.post("/_test/reset", json=fleet()).status_code == 204


# ---- WI-8: requires -----------------------------------------------------------------------

def test_wi8_record_shows_requires():
    r = ok(release("libz", "1.0.0"), 201)["release"]
    assert r == {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0,
                 "requires": []}
    r = ok(post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}, FEED),
           201)["release"]
    assert r == {"ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 0,
                 "requires": []}
    req = [R("libz", "1.0.0", "2.0.0"), R("libq", None, "1.0.0-rc.1"), R("libr", "0.1.0")]
    r = ok(release("app", "2.1.0", req), 201)["release"]
    assert r["requires"] == req and r["package"] == "app"


def test_wi8_requires_as_written_and_unreleased_target_ok():
    req = [{"package": "libz", "range": {"introduced": "1.0.0+b1", "fixed": "2.0.0-rc.1"}}]
    r = ok(release("app", "1.0.0", req), 201)["release"]
    assert r["requires"] == req
    req = [R("lib", "1.0", "2!1.0")]
    assert ok(release("app", "1.0", req, eco="heron"), 201)["release"]["requires"] == req
    req = [R("lib", "0:1.0-1", "1.2")]
    assert ok(release("app", "1.0-1", req, eco="crane"), 201)["release"]["requires"] == req
    assert ok(release("app", "1.0.0", [R("libz", "1.0.0", "1.1.0")], eco="plain"),
              201)["release"]["requires"]


def test_wi8_ten_requirements_ok_eleven_422():
    ten = [R(f"p{i}", "1.0.0") for i in range(10)]
    assert release("app", "1.0.0", ten).status_code == 201
    eleven = [R(f"p{i}", "1.0.0") for i in range(11)]
    assert code(release("app", "2.0.0", eleven)) == (422, "validation_failed")


@pytest.mark.parametrize("bad", [
    "own_package", "twice", "inverted", "equal_bounds", "bad_version", "plain_in_wren",
    "bad_name", "no_range", "no_package", "extra_field", "range_extra", "not_list",
    "item_not_object", "range_not_object", "number_version"])
def test_wi8_bad_requires_422_and_nothing_recorded(bad):
    req = {
        "own_package": [R("app", "1.0.0")],
        "twice": [R("libz", "1.0.0"), R("libz", "2.0.0")],
        "inverted": [R("libz", "2.0.0", "1.0.0")],
        "equal_bounds": [R("libz", "1.0.0", "1.0.0+b2")],
        "bad_version": [R("libz", "1.0")],
        "plain_in_wren": [R("libz", "1.0.0-alpha..1")],
        "bad_name": [R("", "1.0.0")],
        "no_range": [{"package": "libz"}],
        "no_package": [{"range": {"introduced": "1.0.0", "fixed": None}}],
        "extra_field": [{**R("libz", "1.0.0"), "ecosystem": "wren"}],
        "range_extra": [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": None,
                                                      "x": 1}}],
        "not_list": {"package": "libz"},
        "item_not_object": ["libz"],
        "range_not_object": [{"package": "libz", "range": ["1.0.0", "2.0.0"]}],
        "number_version": [{"package": "libz", "range": {"introduced": 1, "fixed": None}}],
    }[bad]
    assert code(release("app", "1.0.0", req)) == (422, "validation_failed")
    # nothing recorded: the same release is still new
    assert release("app", "1.0.0", []).status_code == 201


def test_wi8_requires_idempotent():
    req = [R("libz", "1.0.0", "2.0.0")]
    a = release("app", "1.0.0", req, key="k1")
    b = release("app", "1.0.0", req, key="k1")
    assert (a.status_code, a.json()) == (b.status_code, b.json()) and a.status_code == 201
    c = release("app", "1.0.0", [R("libz", "1.0.0", "3.0.0")], key="k1")
    assert c.status_code == 409


# ---- WI-8: via ----------------------------------------------------------------------------

def spec_fleet(day=0):
    """The deployment of the stage-3 example: libz, api, worker at 1.0.0."""
    rel("libz", "1.0.0", day=day)
    rel("api", "1.0.0", R("libz", None, "1.1.0"), day=day)
    rel("worker", "1.0.0", R("libz", None, "1.1.0"), day=day)


def test_wi8_via_example():
    spec_fleet()
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    adv("A2", "api")
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    assert via() == {"libz": ["api", "worker"], "api": ["api"]}


def test_wi8_via_follows_requirements_that_do_not_hold():
    rel("libz", "1.0.0")
    rel("app", "1.0.0", R("libz", "5.0.0", "6.0.0"))
    adv("A", "libz")
    scan("d1", [("libz", "1.0.0"), ("app", "1.0.0")])
    assert via() == {"libz": ["app"]}


def test_wi8_via_chain_package_order_no_repeats():
    rel("c", "1.0.0")
    rel("b", "1.0.0", R("c", "1.0.0"))
    rel("zed", "1.0.0", R("b", "1.0.0"), R("c", "1.0.0"))
    rel("abe", "1.0.0", R("b", "1.0.0"))
    adv("A", "c")
    adv("B", "b")
    adv("Z", "zed")
    scan("d1", [("c", "1.0.0"), ("b", "1.0.0"), ("zed", "1.0.0"), ("abe", "1.0.0")])
    assert via() == {"c": ["abe", "zed"], "b": ["abe", "zed"], "zed": ["zed"]}


def test_wi8_via_cycle_unreachable_is_empty_and_a_top_reaches_it():
    rel("a", "1.0.0", R("b", "1.0.0"))
    rel("b", "1.0.0", R("a", "1.0.0"))
    rel("c", "1.0.0", R("a", "1.0.0"))
    adv("A", "a")
    adv("B", "b")
    scan("d1", [("a", "1.0.0"), ("b", "1.0.0")])
    assert via() == {"a": [], "b": []}
    scan("d1", [("a", "1.0.0"), ("b", "1.0.0"), ("c", "1.0.0")], day=1)
    assert via() == {"a": ["c"], "b": ["c"]}


def test_wi8_via_only_packages_the_deployment_runs_and_same_ecosystem():
    rel("libz", "1.0.0")
    rel("libz", "1.0.0", eco="plain")
    rel("app", "1.0.0", R("libz", "1.0.0"), R("ghost", "1.0.0"))
    adv("W", "libz")
    adv("P", "libz", eco="plain")
    adv("G", "app")
    ok(post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "app", "version": "1.0.0"}]}, SCANNER), 200)
    got = {(e["ecosystem"], e["package"]): e["via"] for e in exposures(deployment_id="d1")}
    assert got == {("plain", "libz"): ["libz"], ("wren", "app"): ["app"]}
    scan("d2", [("libz", "1.0.0"), ("app", "1.0.0")])
    assert via("d2") == {"libz": ["app"], "app": ["app"]}


def test_wi8_via_uses_the_release_written_another_way():
    rel("libz", "1.0.0")
    rel("app", "1.0.0", R("libz", "1.0.0"))
    adv("A", "libz")
    scan("d1", [("libz", "1.0.0"), ("app", "1.0.0+b7")])
    assert via() == {"libz": ["app"]}


def test_wi8_via_changes_with_scans_per_deployment():
    spec_fleet()
    adv("A1", "libz")
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    scan("d2", [("libz", "1.0.0"), ("worker", "1.0.0")])
    assert via("d2") == {"libz": ["worker"]}
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0")], day=1)
    assert via("d1") == {"libz": ["api"]} and via("d2") == {"libz": ["worker"]}
    scan("d1", [("libz", "1.0.0")], day=2)
    assert via("d1") == {"libz": ["libz"]}


def test_wi8_via_on_team_and_filtered_reads():
    spec_fleet()
    adv("A1", "libz")
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0")])
    rows = ok(get("/exposures", token=T1, limit=10), 200)["exposures"]
    assert [r["via"] for r in rows] == [["api"]]
    rows = ok(get("/exposures", ecosystem="wren", limit=10), 200)["exposures"]
    assert [r["via"] for r in rows] == [["api"]]


def test_wi8_requires_and_via_survive_export_import():
    spec_fleet()
    adv("A1", "libz")
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    k = release("app", "1.0.0", [R("libz", "1.0.0")], key="kk")
    before = exposures()
    doc = C.get("/_test/export").json()
    assert C.post("/_test/reset", json=fleet()).status_code == 204
    assert C.post("/_test/import", json=doc).status_code == 204
    assert exposures() == before
    again = release("app", "1.0.0", [R("libz", "1.0.0")], key="kk")
    assert (again.status_code, again.json()) == (k.status_code, k.json())
    assert release("app", "1.0.0", []).status_code == 409


def restart():
    global C
    subprocess.run(["docker", "kill", CONTAINER], check=True, capture_output=True)
    subprocess.run(["docker", "start", CONTAINER], check=True, capture_output=True)
    C.close()
    C = httpx.Client(base_url=URL, timeout=20)
    deadline = time.monotonic() + 60
    while True:
        try:
            if C.get("/health", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        assert time.monotonic() < deadline
        time.sleep(0.25)


def test_wi8_requires_and_via_survive_sigkill():
    assert CONTAINER, "set CONTAINER for the restart check"
    spec_fleet()
    adv("A1", "libz")
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    k = release("app", "1.0.0", [R("libz", "1.0.0")], key="kk")
    before = exposures()
    restart()
    assert exposures() == before
    again = release("app", "1.0.0", [R("libz", "1.0.0")], key="kk")
    assert (again.status_code, again.json()) == (k.status_code, k.json())


# ---- WI-9: rules 3 and 4 with requirements -----------------------------------------------

def example(slots):
    spec_fleet()
    rel("libz", "1.1.0")
    rel("libz", "2.0.0")
    rel("api", "2.0.0", R("libz", "1.1.0"))
    rel("worker", "2.0.0", R("libz", "1.1.0", "2.0.0"))
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}], sev=95)
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    return plan(0, slots)


def test_wi9_example_three_slots_moves_the_set():
    assert moves(example(3)) == [("d1", "api", "2.0.0"), ("d1", "libz", "1.1.0"),
                                 ("d1", "worker", "2.0.0")]


def test_wi9_example_two_slots_nothing():
    assert moves(example(2)) == []


def test_wi9_example_plenty_of_slots_same_set():
    assert moves(example(50)) == [("d1", "api", "2.0.0"), ("d1", "libz", "1.1.0"),
                                  ("d1", "worker", "2.0.0")]


def test_wi9_requirement_on_upgraded_package_picks_version_that_holds():
    rel("libz", "1.0.0")
    rel("libz", "1.5.0")
    rel("libz", "2.0.0")
    rel("app", "1.0.0", R("libz", "1.0.0", "2.0.0"))
    adv("A", "libz", [{"introduced": None, "fixed": "1.5.0"}])
    scan("d1", [("libz", "1.0.0"), ("app", "1.0.0")])
    assert moves(plan(0, 5)) == [("d1", "libz", "1.5.0")]


def test_wi9_requirement_of_upgraded_package_must_hold():
    rel("libz", "1.0.0")
    rel("app", "1.0.0")
    rel("app", "2.0.0", R("libz", "3.0.0"))
    rel("app", "3.0.0", R("libz", "1.0.0", "2.0.0"))
    adv("A", "app", [{"introduced": None, "fixed": "2.0.0"}])
    scan("d1", [("libz", "1.0.0"), ("app", "1.0.0")])
    assert moves(plan(0, 5)) == [("d1", "app", "3.0.0")]


def test_wi9_requirement_on_package_not_run_never_holds():
    rel("app", "1.0.0")
    rel("app", "2.0.0", R("libq", "1.0.0"))
    rel("libq", "1.0.0")
    adv("A", "app", [{"introduced": None, "fixed": "2.0.0"}])
    scan("d1", [("app", "1.0.0")])
    assert moves(plan(0, 5)) == []


def test_wi9_unrelated_broken_requirement_does_not_block():
    # app's requirement on libq never held; moving libz (which app does not require) is fine
    rel("libq", "1.0.0")
    rel("libz", "1.0.0")
    rel("libz", "2.0.0")
    rel("app", "1.0.0", R("libq", "5.0.0"))
    adv("A", "libz", [{"introduced": None, "fixed": "2.0.0"}])
    scan("d1", [("libq", "1.0.0"), ("libz", "1.0.0"), ("app", "1.0.0")])
    assert moves(plan(0, 5)) == [("d1", "libz", "2.0.0")]


def test_wi9_other_deployments_unaffected_by_one_deployments_requirements():
    spec_fleet()
    rel("libz", "1.1.0")
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0")])
    scan("d2", [("libz", "1.0.0")])
    assert moves(plan(0, 5)) == [("d2", "libz", "1.1.0")]


def test_wi9_set_shares_slots_in_one_ecosystem():
    # the example on two deployments: the six upgrades take three slots
    spec_fleet()
    rel("libz", "1.1.0")
    rel("api", "2.0.0", R("libz", "1.1.0"))
    rel("worker", "2.0.0", R("libz", "1.1.0", "2.0.0"))
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    for d in ("d1", "d2"):
        scan(d, [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    assert len(moves(plan(0, 3))) == 6


def test_wi9_frozen_and_out_of_window_left_alone():
    spec_fleet()
    rel("libz", "1.1.0")
    rel("api", "2.0.0", R("libz", "1.1.0"))
    rel("worker", "2.0.0", R("libz", "1.1.0", "2.0.0"))
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    ok(post("/freezes", {"deployment_id": "d1", "from": 0, "until": 3, "day": 0}, OPS), 201)
    assert moves(plan(0, 5)) == []


def test_wi9_yanked_version_not_used_in_a_set():
    spec_fleet()
    rel("libz", "1.1.0")
    rel("api", "2.0.0", R("libz", "1.1.0"))
    rel("worker", "2.0.0", R("libz", "1.1.0", "2.0.0"))
    rel("worker", "2.1.0", R("libz", "1.1.0", "2.0.0"))
    y = post("/yanks", {"ecosystem": "wren", "package": "worker", "version": "2.0.0",
                        "day": 0}, FEED)
    assert y.status_code in (200, 201), y.text
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    got = moves(plan(0, 5))
    assert ("d1", "worker", "2.0.0") not in got
    assert got == [("d1", "api", "2.0.0"), ("d1", "libz", "1.1.0"), ("d1", "worker", "2.1.0")]


@pytest.mark.skipif(not POLICY, reason="POLICY=1: the starting policy's fewest-upgrade set")
def test_wi9_policy_fewest_set_and_tie():
    # moving libz needs app moved; app 2.0.0 needs libq moved too, app 3.0.0 does not
    rel("libz", "1.0.0")
    rel("libz", "2.0.0")
    rel("libq", "1.0.0")
    rel("libq", "2.0.0")
    rel("app", "1.0.0", R("libz", "1.0.0", "2.0.0"))
    rel("app", "2.0.0", R("libz", "2.0.0"), R("libq", "2.0.0"))
    rel("app", "3.0.0", R("libz", "2.0.0"))
    adv("A", "libz", [{"introduced": None, "fixed": "2.0.0"}])
    scan("d1", [("libz", "1.0.0"), ("libq", "1.0.0"), ("app", "1.0.0")])
    assert moves(plan(0, 5)) == [("d1", "app", "3.0.0"), ("d1", "libz", "2.0.0")]


# ---- WI-10: as_of -------------------------------------------------------------------------

def history():
    """d1 runs libz 1.0.0 from day 0, A1 (sev 95) opens day 0, d1 moves to 1.1.0 on day 3;
    A2 flagged exploited on day 2; d1's criticality changes on day 2; via changes day 1."""
    spec_fleet()
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}], sev=95)
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0")])
    rel("libz", "1.1.0", day=1)
    adv("A2", "api", sev=50, day=1)
    scan("d1", [("libz", "1.0.0"), ("api", "1.0.0")], day=1)
    ok(post("/advisories/A2/exploited", {"day": 2}, FEED), 200)
    ok(post("/deployments/d1/changes", {"day": 2, "criticality": 5, "windows": [1]}, OPS), 200)
    scan("d1", [("libz", "1.1.0"), ("api", "1.0.0")], day=3)
    scan("d2", [("libz", "1.0.0")], day=12)


def rows(**p):
    return [(e["deployment_id"], e["advisory_id"], e["version"], e["via"], e["exploited"],
             e["overdue"]) for e in exposures(**p)]


def test_wi10_exposures_as_of():
    history()
    assert rows(as_of=0) == [("d1", "A1", "1.0.0", ["api", "worker"], False, False)]
    assert rows(as_of=1) == [("d1", "A1", "1.0.0", ["api"], False, False),
                             ("d1", "A2", "1.0.0", ["api"], False, False)]
    assert rows(as_of=2) == [("d1", "A1", "1.0.0", ["api"], False, False),
                             ("d1", "A2", "1.0.0", ["api"], True, False)]
    assert rows(as_of=3) == [("d1", "A2", "1.0.0", ["api"], True, False)]
    assert rows(as_of=11) == [("d1", "A2", "1.0.0", ["api"], True, False)]
    assert rows(as_of=12) == [("d1", "A2", "1.0.0", ["api"], True, False),
                              ("d2", "A1", "1.0.0", ["libz"], False, False)]
    assert rows() == rows(as_of=12)


def test_wi10_overdue_as_of():
    rel("libz", "1.0.0")
    adv("A1", "libz", sev=95)                       # fix_by 7
    scan("d1", [("libz", "1.0.0")])
    scan("d2", [("libz", "1.0.0")], day=20)
    assert [e["overdue"] for e in exposures(as_of=7, deployment_id="d1")] == [False]
    assert [e["overdue"] for e in exposures(as_of=8, deployment_id="d1")] == [True]
    assert [e["fix_by"] for e in exposures(as_of=8, deployment_id="d1")] == [7]


def test_wi10_summary_as_of():
    history()
    s = ok(get("/summary", as_of=2), 200)
    # d1 criticality 5 from day 2; A1 sev 95 fix_by 7; A2 sev 50 exploited day 2
    assert s == {"day": 2, "open_exposures": 2, "overdue": 0, "exploited_open": 1,
                 "risk": 5 * 95 + 5 * 50 * 10}
    s = ok(get("/summary", as_of=1), 200)
    assert s == {"day": 1, "open_exposures": 2, "overdue": 0, "exploited_open": 0,
                 "risk": 2 * 95 + 2 * 50}
    s = ok(get("/summary", as_of=11), 200)
    assert s == {"day": 11, "open_exposures": 1, "overdue": 0, "exploited_open": 1,
                 "risk": 5 * 50 * 10}
    assert ok(get("/summary"), 200)["day"] == 12


def test_wi10_deployment_as_of():
    history()
    d = ok(get("/deployments/d1", as_of=1), 200)["deployment"]
    assert (d["criticality"], d["windows"], d["last_scan_day"]) == (2, ALLWEEK, 1)
    assert [(p["package"], p["version"]) for p in d["packages"]] == \
        [("api", "1.0.0"), ("libz", "1.0.0")]
    d = ok(get("/deployments/d1", as_of=2), 200)["deployment"]
    assert (d["criticality"], d["windows"], d["last_scan_day"]) == (5, [1], 1)
    d = ok(get("/deployments/d2", as_of=11), 200)["deployment"]
    assert (d["last_scan_day"], d["packages"]) == (None, [])
    d = ok(get("/deployments/d1", token=T1, as_of=0), 200)["deployment"]
    assert d["last_scan_day"] == 0 and len(d["packages"]) == 3
    assert get("/deployments/d1", token=T2, as_of=0).status_code in (403, 404)


@pytest.mark.parametrize("value", ["-1", "13", "x", "1.0", "", "1e1"])
def test_wi10_bad_as_of_422(value):
    history()
    for path in ("/exposures", "/summary", "/deployments/d1"):
        assert code(get(path, as_of=value)) == (422, "validation_failed"), (path, value)


def test_wi10_as_of_bounds_and_other_params():
    history()
    assert ok(get("/exposures", as_of=0, limit=1), 200)["has_more"] is False
    assert len(ok(get("/exposures", as_of=12, limit=1), 200)["exposures"]) == 1
    assert ok(get("/exposures", as_of=12, limit=1), 200)["has_more"] is True
    assert [e["deployment_id"] for e in exposures(as_of=12, deployment_id="d2")] == ["d2"]
    assert exposures(as_of=12, ecosystem="plain") == []
    assert [e["deployment_id"] for e in ok(get("/exposures", token=T2, as_of=12, limit=9),
                                           200)["exposures"]] == ["d2"]
    assert code(get("/exposures", as_of=12, limit=0)) == (422, "validation_failed")


def test_wi10_later_requests_do_not_change_the_past():
    history()
    before = {d: rows(as_of=d) for d in range(13)}
    rel("libz", "9.0.0", day=13)
    rel("api", "9.0.0", R("libz", "9.0.0"), day=13)
    scan("d1", [("libz", "1.0.0"), ("api", "9.0.0")], day=14)
    plan(14, 5)
    assert {d: rows(as_of=d) for d in range(13)} == before
    assert ok(get("/deployments/d1", as_of=3), 200)["deployment"]["last_scan_day"] == 3


def test_wi10_as_of_survives_export_import_and_sigkill():
    history()
    before = ({d: rows(as_of=d) for d in range(13)},
              [ok(get("/summary", as_of=d), 200) for d in range(13)],
              [ok(get("/deployments/d1", as_of=d), 200) for d in range(13)])
    doc = C.get("/_test/export").json()
    assert C.post("/_test/reset", json=fleet()).status_code == 204
    assert C.post("/_test/import", json=doc).status_code == 204
    after = ({d: rows(as_of=d) for d in range(13)},
             [ok(get("/summary", as_of=d), 200) for d in range(13)],
             [ok(get("/deployments/d1", as_of=d), 200) for d in range(13)])
    assert after == before
    if CONTAINER:
        restart()
        again = ({d: rows(as_of=d) for d in range(13)},
                 [ok(get("/summary", as_of=d), 200) for d in range(13)],
                 [ok(get("/deployments/d1", as_of=d), 200) for d in range(13)])
        assert again == before


def test_wi10_end_of_day_with_several_requests_on_one_day():
    rel("libz", "1.0.0")
    rel("libz", "1.1.0")
    rel("libz", "1.2.0")
    rel("app", "1.0.0", R("libz", "1.0.0"))
    adv("A1", "libz", [{"introduced": None, "fixed": "1.2.0"}], sev=95)
    adv("A2", "libz", [{"introduced": None, "fixed": "1.1.0"}], sev=50)
    scan("d1", [("libz", "1.0.0")], day=1)
    scan("d1", [("libz", "1.1.0"), ("app", "1.0.0")], day=1)      # same day: A2 closes
    scan("d2", [("libz", "1.0.0")], day=2)
    scan("d2", [("libz", "1.2.0")], day=2)                        # opens and closes on day 2
    ok(post("/deployments/d1/changes", {"day": 2, "criticality": 1}, OPS), 200)
    ok(post("/deployments/d1/changes", {"day": 2, "criticality": 4}, OPS), 200)
    scan("d3", [("libz", "1.0.0")], day=3)
    assert rows(as_of=0) == []
    assert rows(as_of=1) == [("d1", "A1", "1.1.0", ["app"], False, False)]
    assert rows(as_of=2) == [("d1", "A1", "1.1.0", ["app"], False, False)]
    assert ok(get("/summary", as_of=2), 200)["risk"] == 4 * 95
    d = ok(get("/deployments/d1", as_of=1), 200)["deployment"]
    assert [(p["package"], p["version"]) for p in d["packages"]] == \
        [("app", "1.0.0"), ("libz", "1.1.0")] and d["last_scan_day"] == 1
    assert ok(get("/deployments/d1", as_of=2), 200)["deployment"]["criticality"] == 4


def test_wi10_paging_with_as_of():
    history()
    first = ok(get("/exposures", as_of=12, limit=1), 200)
    e = first["exposures"][0]
    rest = ok(get("/exposures", as_of=12, limit=1,
                  after=f"{e['deployment_id']}/{e['advisory_id']}"), 200)
    assert [x["deployment_id"] for x in first["exposures"] + rest["exposures"]] == ["d1", "d2"]
    assert rest["has_more"] is False
    assert code(get("/exposures", as_of="x", limit="x")) == (422, "validation_failed")


def test_wi10_replayed_scan_and_plan_answers_are_the_first_ones():
    spec_fleet()
    rel("libz", "1.1.0")
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    body = {"day": 0, "packages": [{"ecosystem": "wren", "package": "libz", "version": "1.0.0"}]}
    first = post("/deployments/d2/scans", body, SCANNER, key="sk")
    pl = post("/plans", {"day": 0, "slots": 5}, OPS, key="pk")
    ok(post("/deployments/d2/changes", {"day": 1, "criticality": 5, "windows": [2]}, OPS), 200)
    scan("d2", [("libz", "1.1.0")], day=1)
    rel("libz", "1.2.0", day=2)

    def same():
        again = post("/deployments/d2/scans", body, SCANNER, key="sk")
        assert (again.status_code, again.json()) == (first.status_code, first.json())
        again = post("/plans", {"day": 0, "slots": 5}, OPS, key="pk")
        assert (again.status_code, again.json()) == (pl.status_code, pl.json())
    same()
    doc = C.get("/_test/export").json()
    assert C.post("/_test/reset", json=fleet()).status_code == 204
    assert C.post("/_test/import", json=doc).status_code == 204
    same()
    if CONTAINER:
        restart()
        same()


def test_wi10_current_summary_follows_every_accepted_request():
    rel("libz", "1.0.0")
    adv("A1", "libz", sev=95)                         # fix_by 7
    scan("d1", [("libz", "1.0.0")])
    assert ok(get("/summary"), 200)["overdue"] == 0
    plan(8, 5)                                        # a plan alone moves the highest day
    s = ok(get("/summary"), 200)
    assert (s["day"], s["overdue"], s["risk"]) == (8, 1, 2 * 95 * 5)
    ok(post("/advisories/A1/exploited", {"day": 9}, FEED), 200)
    s = ok(get("/summary"), 200)
    assert (s["day"], s["exploited_open"], s["risk"]) == (9, 1, 2 * 95 * 50)
    ok(post("/deployments/d1/changes", {"day": 9, "criticality": 4}, OPS), 200)
    assert ok(get("/summary"), 200)["risk"] == 4 * 95 * 50
    assert ok(get("/summary", as_of=9), 200) == ok(get("/summary"), 200)
    doc = C.get("/_test/export").json()
    assert C.post("/_test/reset", json=fleet()).status_code == 204
    assert ok(get("/summary"), 200)["open_exposures"] == 0
    assert C.post("/_test/import", json=doc).status_code == 204
    assert ok(get("/summary"), 200)["risk"] == 4 * 95 * 50
