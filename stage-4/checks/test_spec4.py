"""Checker's stage-4 spec checks (stage-4.md): amendments and withdrawals, exploits found
late (`since`), accepted risk, rule 5 with the severity of the day read, plans leaving
accepted exposures off (WI-12, `-k wi12`); exposures over time, late scans, `known`, failed
upgrades (WI-13, `-k wi13`).

  BASE_URL=http://127.0.0.1:PORT CONTAINER=<name> python -m pytest -q test_spec4.py

Also run ../../stage-1/checks/test_spec.py, ../../stage-2/checks/test_spec2.py and
../../stage-3/checks/test_spec3.py against the stage-4 service. POLICY=1 also requires the
stage-4 starting policy's exact choices.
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


def amend(aid, body, key=None):
    return post(f"/advisories/{aid}/amendments", body, FEED, key=key)


def withdraw(aid, day, key=None):
    return post(f"/advisories/{aid}/withdrawal", {"day": day}, FEED, key=key)


def flag(aid, day, since=None, key=None):
    body = {"day": day, **({} if since is None else {"since": since})}
    return post(f"/advisories/{aid}/exploited", body, FEED, key=key)


def accept(dep, aid, until, day, token=OPS, key=None):
    return post("/acceptances", {"deployment_id": dep, "advisory_id": aid, "until": until,
                                 "day": day}, token, key=key)


def rows(**p):
    return [(e["deployment_id"], e["advisory_id"], e["version"]) for e in exposures(**p)]


def one(**p):
    found = exposures(**p)
    assert len(found) == 1, found
    return found[0]


def base():
    """d1 runs libz 1.0.0 from day 0; A1 covers below 1.1.0, severity 50 (fix_by +90)."""
    rel("libz", "1.0.0")
    rel("libz", "1.1.0")
    rel("libz", "2.0.0")
    adv("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}], sev=50)
    scan("d1", [("libz", "1.0.0")])


# ---- WI-12: amendments and withdrawals ----------------------------------------------------

def test_wi12_amendment_record_and_new_coverage():
    base()
    a = ok(get("/advisories/A1"), 200)["advisory"]
    assert (a["amended_day"], a["withdrawn_day"]) == (None, None)
    r = ok(amend("A1", {"day": 2, "ranges": [{"introduced": "1.1.0", "fixed": "2.0.0"}]}),
           200)["advisory"]
    assert r["ranges"] == [{"introduced": "1.1.0", "fixed": "2.0.0"}]
    assert (r["severity"], r["amended_day"], r["withdrawn_day"]) == (50, 2, None)
    assert rows() == []                                     # 1.0.0 no longer covered
    scan("d2", [("libz", "1.1.0")], day=2)
    assert rows() == [("d2", "A1", "1.1.0")]
    assert rows(as_of=1) == [("d1", "A1", "1.0.0")]         # the past as it was covered
    r = ok(amend("A1", {"day": 3, "severity": 95}), 200)["advisory"]
    assert (r["severity"], r["amended_day"], r["ranges"][0]["fixed"]) == (95, 3, "2.0.0")
    assert ok(get("/advisories/A1"), 200)["advisory"] == r


@pytest.mark.parametrize("body", [
    {"day": 1}, {"ranges": [{"introduced": None, "fixed": "2.0.0"}]},
    {"day": 1, "severity": 101}, {"day": 1, "severity": -1}, {"day": 1, "severity": "50"},
    {"day": 1, "ranges": []}, {"day": 1, "ranges": [{"introduced": "2.0.0", "fixed": "1.0.0"}]},
    {"day": 1, "ranges": [{"introduced": "x", "fixed": None}]}, {"day": 1, "severity": 50, "x": 1},
    {"day": -1, "severity": 50}, {"day": "1", "severity": 50}])
def test_wi12_bad_amendment_422_changes_nothing(body):
    base()
    before = ok(get("/advisories/A1"), 200)["advisory"]
    assert code(amend("A1", body)) == (422, "validation_failed")
    assert ok(get("/advisories/A1"), 200)["advisory"] == before


def test_wi12_amend_unknown_404_and_stale_409():
    base()
    assert amend("NOPE", {"day": 1, "severity": 10}).status_code == 404
    assert withdraw("NOPE", 1).status_code == 404
    scan("d2", [("libz", "1.0.0")], day=30)
    assert code(amend("A1", {"day": 29, "severity": 10})) == (409, "stale_time")
    assert code(withdraw("A1", 29)) == (409, "stale_time")


def test_wi12_severity_amendment_moves_fix_by_now_and_as_of():
    base()                                                  # opened 0, sev 50: fix_by 90
    scan("d2", [("libz", "1.0.0")], day=5)                  # opened 5
    ok(amend("A1", {"day": 10, "severity": 95}), 200)       # +7
    got = {e["deployment_id"]: (e["fix_by"], e["overdue"]) for e in exposures()}
    assert got == {"d1": (7, True), "d2": (12, False)}
    got = {e["deployment_id"]: e["fix_by"] for e in exposures(as_of=9)}
    assert got == {"d1": 90, "d2": 95}
    got = {e["deployment_id"]: (e["fix_by"], e["overdue"]) for e in exposures(as_of=10)}
    assert got == {"d1": (7, True), "d2": (12, False)}
    s = ok(get("/summary"), 200)
    assert (s["overdue"], s["risk"]) == (1, 2 * 95 * 5 + 3 * 95)
    assert ok(get("/summary", as_of=9), 200)["risk"] == 2 * 50 + 3 * 50


def test_wi12_withdrawal_closes_and_exposes_nothing_after():
    base()
    r = ok(withdraw("A1", 4), 200)["advisory"]
    assert (r["withdrawn_day"], r["amended_day"]) == (4, None)
    assert rows() == [] and rows(as_of=3) == [("d1", "A1", "1.0.0")]
    scan("d2", [("libz", "1.0.0")], day=5)
    assert rows() == []
    assert code(amend("A1", {"day": 5, "severity": 10})) == (409, "withdrawn")
    assert code(withdraw("A1", 5)) == (409, "withdrawn")
    assert code(flag("A1", 5)) == (409, "withdrawn")
    assert ok(get("/summary"), 200)["open_exposures"] == 0


def test_wi12_amend_and_withdraw_idempotent():
    base()
    a = amend("A1", {"day": 1, "severity": 70}, key="ak")
    b = amend("A1", {"day": 1, "severity": 70}, key="ak")
    assert (a.status_code, a.json()) == (b.status_code, b.json()) == (200, a.json())
    assert amend("A1", {"day": 1, "severity": 71}, key="ak").status_code == 409
    w1 = withdraw("A1", 2, key="wk")
    w2 = withdraw("A1", 2, key="wk")
    assert (w1.status_code, w1.json()) == (w2.status_code, w2.json()) == (200, w1.json())


def test_wi12_amendment_reopens_and_new_opened_day():
    base()
    ok(amend("A1", {"day": 2, "ranges": [{"introduced": "5.0.0", "fixed": None}]}), 200)
    assert rows() == []
    ok(amend("A1", {"day": 6, "ranges": [{"introduced": None, "fixed": "1.1.0"}]}), 200)
    assert [(e["opened_day"]) for e in exposures()] == [6]   # a new exposure


# ---- WI-12: exploits found late -----------------------------------------------------------

def test_wi12_since_sets_exploited_day_and_weights():
    rel("libz", "1.0.0")
    adv("A1", "libz", sev=50, day=2)
    scan("d1", [("libz", "1.0.0")], day=2)
    r = ok(flag("A1", 10, since=4), 200)["advisory"]
    assert r["exploited_day"] == 4
    assert [e["exploited"] for e in exposures(as_of=3)] == [False]
    assert [e["exploited"] for e in exposures(as_of=4)] == [True]
    assert ok(get("/summary", as_of=3), 200)["risk"] == 2 * 50
    assert ok(get("/summary", as_of=4), 200)["risk"] == 2 * 50 * 10
    assert ok(get("/summary", as_of=4), 200)["exploited_open"] == 1


@pytest.mark.parametrize("since", [11, -1, "4", 4.5])
def test_wi12_bad_since_422(since):
    rel("libz", "1.0.0")
    adv("A1", "libz", day=2)
    body = {"day": 10, "since": since}
    assert code(post("/advisories/A1/exploited", body, FEED)) == (422, "validation_failed")
    assert ok(get("/advisories/A1"), 200)["advisory"]["exploited_day"] is None


def test_wi12_since_before_publication_409_and_bounds_ok():
    rel("libz", "1.0.0")
    adv("A1", "libz", day=2)
    assert code(flag("A1", 10, since=1)) == (409, "before_publication")
    assert ok(flag("A1", 10, since=10), 200)["advisory"]["exploited_day"] == 10
    adv("A2", "libz", day=10)
    assert ok(flag("A2", 10, since=10), 200)["advisory"]["exploited_day"] == 10
    adv("A3", "libz", day=10)
    assert ok(flag("A3", 11), 200)["advisory"]["exploited_day"] == 11
    assert code(flag("A3", 12, since=11)) == (409, "already_exploited")


# ---- WI-12: acceptances -------------------------------------------------------------------

def test_wi12_acceptance_shape_and_accepted_until():
    base()
    r = ok(accept("d1", "A1", 40, 12, token=T1), 201)
    assert r == {"acceptance": {"deployment_id": "d1", "advisory_id": "A1", "from": 12,
                                "until": 40}}
    e = one()
    assert e["accepted_until"] == 40
    ok(accept("d1", "A1", 30, 12), 201)
    assert one()["accepted_until"] == 40                    # the highest covering until
    assert exposures(as_of=11)[0]["accepted_until"] is None
    ok(accept("d1", "A1", 60, 20), 201)
    assert one()["accepted_until"] == 60
    assert exposures(as_of=15)[0]["accepted_until"] == 40


def test_wi12_accepted_not_overdue_weight_zero_until_it_ends():
    rel("libz", "1.0.0")
    adv("A1", "libz", sev=95)                               # fix_by 7
    scan("d1", [("libz", "1.0.0")])
    scan("d2", [("libz", "1.0.0")])
    ok(accept("d1", "A1", 10, 8), 201)
    s = ok(get("/summary"), 200)
    assert (s["open_exposures"], s["overdue"], s["risk"]) == (2, 1, 3 * 95 * 5)
    got = {e["deployment_id"]: (e["overdue"], e["accepted_until"]) for e in exposures()}
    assert got == {"d1": (False, 10), "d2": (True, None)}
    scan("d3", [], day=11)
    got = {e["deployment_id"]: (e["overdue"], e["accepted_until"]) for e in exposures()}
    assert got["d1"] == (True, None)
    assert ok(get("/summary", as_of=9), 200)["risk"] == 3 * 95 * 5
    assert ok(get("/summary", as_of=11), 200)["risk"] == 2 * 95 * 5 + 3 * 95 * 5


@pytest.mark.parametrize("bad", [
    {"until": 11}, {"until": "40"}, {"until": None}, {"day": -1}, {"extra": 1},
    {"deployment_id": ""}, {"advisory_id": 5}])
def test_wi12_bad_acceptance_422(bad):
    base()
    body = {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12, **bad}
    r = post("/acceptances", body, OPS)
    assert code(r) == (422, "validation_failed"), r.text


def test_wi12_acceptance_404_409_and_auth():
    base()
    scan("d2", [("libz", "1.0.0")])
    assert code(accept("dX", "A1", 40, 1)) == (404, "not_found")
    assert code(accept("d2", "A1", 40, 1, token=T1)) == (404, "not_found")   # t2's
    assert accept("d1", "A1", 40, 1, token=SCANNER).status_code in (401, 403)
    assert accept("d1", "A1", 40, 1, token=FEED).status_code in (401, 403)
    assert code(accept("d1", "NOPE", 40, 1)) == (409, "not_exposed")
    adv("A2", "libz", [{"introduced": "5.0.0", "fixed": None}], day=1)
    assert code(accept("d1", "A2", 40, 1)) == (409, "not_exposed")
    assert code(accept("d3", "A1", 40, 1)) == (409, "not_exposed")
    assert ok(accept("d2", "A1", 40, 1, token=T2), 201)


def test_wi12_acceptance_idempotent():
    base()
    a = accept("d1", "A1", 40, 1, key="k")
    b = accept("d1", "A1", 40, 1, key="k")
    assert (a.status_code, a.json()) == (b.status_code, b.json()) and a.status_code == 201
    assert accept("d1", "A1", 41, 1, key="k").status_code == 409


def test_wi12_acceptance_needs_an_open_exposure_now():
    base()
    scan("d1", [("libz", "1.1.0")], day=2)
    assert code(accept("d1", "A1", 40, 2)) == (409, "not_exposed")


@pytest.mark.skipif(not POLICY, reason="POLICY=1: the starting policy leaves accepted off")
def test_wi12_plan_leaves_accepted_off():
    base()
    scan("d2", [("libz", "1.0.0")])
    ok(accept("d1", "A1", 40, 0), 201)
    assert moves(plan(0, 5)) == [("d2", "libz", "1.1.0")]


def test_wi12_plan_still_closes_unaccepted():
    base()
    ok(accept("d1", "A1", 40, 0), 201)
    scan("d2", [("libz", "1.0.0")])
    got = moves(plan(0, 5))
    assert ("d2", "libz", "1.1.0") in got or ("d2", "libz", "2.0.0") in got


def test_wi12_records_survive_export_import_and_sigkill():
    base()
    ok(amend("A1", {"day": 1, "severity": 95}), 200)
    ok(flag("A1", 2, since=1), 200)
    k = accept("d1", "A1", 40, 2, key="ak")
    adv("A2", "libz", day=2)
    ok(withdraw("A2", 3), 200)
    snap = (exposures(), [ok(get("/summary", as_of=d), 200) for d in range(4)],
            ok(get("/advisories/A1"), 200), ok(get("/advisories/A2"), 200))
    doc = C.get("/_test/export").json()
    assert C.post("/_test/reset", json=fleet()).status_code == 204
    assert C.post("/_test/import", json=doc).status_code == 204
    assert (exposures(), [ok(get("/summary", as_of=d), 200) for d in range(4)],
            ok(get("/advisories/A1"), 200), ok(get("/advisories/A2"), 200)) == snap
    again = accept("d1", "A1", 40, 2, key="ak")
    assert (again.status_code, again.json()) == (k.status_code, k.json())
    if CONTAINER:
        restart()
        assert (exposures(), [ok(get("/summary", as_of=d), 200) for d in range(4)],
                ok(get("/advisories/A1"), 200), ok(get("/advisories/A2"), 200)) == snap


# ---- WI-13: late scans, exposures over time, known ----------------------------------------

def test_wi13_late_scan_window_14_and_other_requests_keep_rule_3():
    base()
    scan("d2", [("libz", "1.1.0")], day=20)
    assert scan("d1", [("libz", "1.1.0")], day=6)           # 14 below
    assert code(post("/deployments/d1/scans", {"day": 5, "packages": []}, SCANNER)) == \
        (409, "stale_time")
    assert code(release("libz", "3.0.0", day=19)) == (409, "stale_time")
    assert code(amend("A1", {"day": 19, "severity": 10})) == (409, "stale_time")


def test_wi13_late_scan_changes_running_only_until_the_next_scan():
    base()                                                  # d1 1.0.0 from 0
    scan("d1", [("libz", "2.0.0")], day=10)
    scan("d1", [("libz", "1.0.0")], day=12)                 # highest 12
    scan("d1", [("libz", "2.0.0")], day=5)                  # late: 2.0.0 on 5..9 only
    assert rows(as_of=4) == [("d1", "A1", "1.0.0")]
    assert rows(as_of=5) == [] and rows(as_of=9) == [] and rows(as_of=11) == []
    assert rows(as_of=12) == [("d1", "A1", "1.0.0")]
    d = ok(get("/deployments/d1"), 200)["deployment"]
    assert d["last_scan_day"] == 12 and d["packages"][0]["version"] == "1.0.0"
    assert ok(get("/deployments/d1", as_of=7), 200)["deployment"]["last_scan_day"] == 5
    assert one()["opened_day"] == 12


def test_wi13_opened_day_is_first_moment():
    rel("libz", "1.0.0")
    rel("libz", "2.0.0")
    adv("A1", "libz", [{"introduced": None, "fixed": "2.0.0"}])
    scan("d1", [("libz", "1.0.0")], day=10)
    scan("d1", [("libz", "1.0.0")], day=3)                  # late, earlier
    e = one()
    assert e["opened_day"] == 3 and e["fix_by"] == 93
    assert rows(as_of=3) == [("d1", "A1", "1.0.0")] and rows(as_of=2) == []


def test_wi13_same_day_order_is_acceptance_order():
    base()
    scan("d1", [("libz", "2.0.0")], day=10)
    scan("d1", [("libz", "1.1.0")], day=4)
    scan("d1", [("libz", "1.0.0")], day=4)                  # later on the same day wins
    assert rows(as_of=4) == [("d1", "A1", "1.0.0")]
    assert ok(get("/deployments/d1", as_of=4), 200)["deployment"]["packages"][0]["version"] \
        == "1.0.0"


def test_wi13_known_reads():
    base()
    scan("d1", [("libz", "1.1.0")], day=10)                 # closes on 10
    scan("d2", [("libz", "1.0.0")], day=11)
    scan("d1", [("libz", "1.1.0")], day=8)                  # late: closed from 8
    assert rows(as_of=8) == []
    assert rows(as_of=8, known=10) == [("d1", "A1", "1.0.0")]
    assert rows(as_of=8, known=11) == []                    # the late scan came after 11 began
    assert rows(as_of=11, known=11) == [("d2", "A1", "1.0.0")]
    s = ok(get("/summary", as_of=8, known=10), 200)
    assert (s["day"], s["open_exposures"], s["risk"]) == (8, 1, 2 * 50)
    assert ok(get("/summary", as_of=8), 200)["open_exposures"] == 0


@pytest.mark.parametrize("params", [
    {"known": 10}, {"as_of": 8, "known": 7}, {"as_of": 8, "known": 12},
    {"as_of": 8, "known": "x"}, {"as_of": 8, "known": -1}])
def test_wi13_bad_known_422(params):
    base()
    scan("d1", [("libz", "1.1.0")], day=11)
    for path in ("/exposures", "/summary"):
        assert code(get(path, **params)) == (422, "validation_failed"), (path, params)


def test_wi13_known_with_paging_and_filters():
    base()
    scan("d2", [("libz", "1.0.0")], day=3)
    scan("d3", [("libz", "1.0.0")], day=4)
    got = ok(get("/exposures", as_of=4, known=4, limit=1), 200)
    assert got["has_more"] is True and len(got["exposures"]) == 1
    assert [e["deployment_id"] for e in exposures(as_of=4, known=4, deployment_id="d3")] == \
        ["d3"]


def test_wi13_failed_upgrade_leaves_exposure_open():
    base()
    p = plan(0, 5)
    assert p["upgrades"]
    assert rows() == [("d1", "A1", "1.0.0")]                # no scan came: still open
    scan("d2", [], day=1)
    assert rows() == [("d1", "A1", "1.0.0")]


def test_wi13_history_survives_export_import_and_sigkill():
    base()
    scan("d1", [("libz", "1.1.0")], day=10)
    scan("d2", [("libz", "1.0.0")], day=11)
    scan("d1", [("libz", "1.1.0")], day=8)
    reads = lambda: ([rows(as_of=d) for d in range(12)],  # noqa: E731
                     [rows(as_of=8, known=k) for k in (8, 9, 10, 11)],
                     ok(get("/summary", as_of=8, known=10), 200))
    before = reads()
    doc = C.get("/_test/export").json()
    assert C.post("/_test/reset", json=fleet()).status_code == 204
    assert C.post("/_test/import", json=doc).status_code == 204
    assert reads() == before
    if CONTAINER:
        restart()
        assert reads() == before
