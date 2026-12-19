"""Checker's stage-2 spec checks: ecosystems, versions, slot sharing, yanks, freezes,
export/import of the new state (stage-2.md). Run the stage-1 suite as well
(../../stage-1/checks/test_spec.py) for "stage-1 still applies".

  BASE_URL=http://127.0.0.1:PORT CONTAINER=<name> python -m pytest -q test_spec2.py

POLICY=1 also requires the exact targets of the stage-2 starting policy where a check would
otherwise accept any target the rules allow.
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


def fleet():
    return {"teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
            "deployments": [
                {"deployment_id": f"d{i}", "team_id": "t1" if i % 2 else "t2",
                 "criticality": 1 + i % 5, "windows": ALLWEEK} for i in range(1, 6)],
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


C = httpx.Client(base_url=URL, timeout=10)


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


def rel(eco, pkg, *versions, day=0):
    for v in versions:
        ok(post("/releases", {"ecosystem": eco, "package": pkg, "version": v, "day": day}, FEED),
           201)


def adv(aid, eco, pkg, ranges, sev=50, day=0):
    return ok(post("/advisories", {"advisory_id": aid, "ecosystem": eco, "package": pkg,
                                   "ranges": ranges, "severity": sev, "likelihood": 0,
                                   "day": day}, FEED), 201)


def scan(dep, entries, day=0):
    return ok(post(f"/deployments/{dep}/scans", {"day": day, "packages": [
        {"ecosystem": e, "package": p, "version": v} for e, p, v in entries]}, SCANNER), 200)


def exposures(**params):
    return ok(get("/exposures", limit=500, **params), 200)["exposures"]


def plan(day, slots):
    return ok(post("/plans", {"day": day, "slots": slots}, OPS), 201)["plan"]


@pytest.fixture(autouse=True)
def fresh():
    assert C.post("/_test/reset", json=fleet()).status_code == 204


# ---- ecosystems ---------------------------------------------------------------------------

def test_records_carry_ecosystem_and_default_plain():
    r = ok(post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}, FEED), 201)
    assert r["release"] == {"ecosystem": "plain", "package": "libz", "version": "1.0.0",
                            "day": 0}
    r = ok(post("/releases", {"ecosystem": "heron", "package": "libz", "version": "2.0",
                              "day": 0}, FEED), 201)
    assert r["release"] == {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0}
    a = adv("A1", "heron", "libz", [{"introduced": None, "fixed": "3"}])["advisory"]
    assert a["ecosystem"] == "heron" and a["package"] == "libz"
    a = ok(post("/advisories", {"advisory_id": "A2", "package": "libz", "ranges": [
        {"introduced": None, "fixed": "2.0.0"}], "severity": 1, "likelihood": 0, "day": 0},
        FEED), 201)["advisory"]
    assert a["ecosystem"] == "plain"
    d = ok(post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": "heron", "package": "libz", "version": "2.0.0"},
        {"package": "libz", "version": "1.0.0"}]}, SCANNER), 200)["deployment"]
    assert d["packages"] == [{"ecosystem": "heron", "package": "libz", "version": "2.0.0"},
                             {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    e = exposures()
    assert sorted((x["advisory_id"], x["ecosystem"], x["package"], x["version"]) for x in e) \
        == [("A1", "heron", "libz", "2.0.0"), ("A2", "plain", "libz", "1.0.0")]
    assert ok(get("/advisories/A1"), 200)["advisory"]["ecosystem"] == "heron"


@pytest.mark.parametrize("eco", ["pip", "Plain", "", None, 1, ["wren"]])
def test_unknown_ecosystem_422(eco):
    assert code(post("/releases", {"ecosystem": eco, "package": "a", "version": "1.0.0",
                                   "day": 0}, FEED)) == (422, "validation_failed")
    assert code(post("/advisories", {"advisory_id": "A", "ecosystem": eco, "package": "a",
                                     "ranges": [{"introduced": None, "fixed": None}],
                                     "severity": 1, "likelihood": 0, "day": 0}, FEED)) \
        == (422, "validation_failed")
    rel("plain", "a", "1.0.0")
    assert code(post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": eco, "package": "a", "version": "1.0.0"}]}, SCANNER)) \
        == (422, "validation_failed")
    assert code(post("/yanks", {"ecosystem": eco, "package": "a", "version": "1.0.0",
                                "day": 0}, FEED)) == (422, "validation_failed")


def test_same_name_two_ecosystems_are_two_packages_and_order():
    rel("wren", "libz", "1.0.0")
    rel("crane", "libz", "1.0.0")
    rel("crane", "aaa", "1")
    rel("plain", "zzz", "1.0.0")
    assert code(post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": "heron", "package": "libz", "version": "1.0"}]}, SCANNER)) \
        == (409, "unknown_release")
    d = scan("d1", [("wren", "libz", "1.0.0"), ("plain", "zzz", "1.0.0"),
                    ("crane", "libz", "1.0.0"), ("crane", "aaa", "1")])["deployment"]
    assert [(p["ecosystem"], p["package"]) for p in d["packages"]] == [
        ("crane", "aaa"), ("crane", "libz"), ("plain", "zzz"), ("wren", "libz")]
    # same package name twice in a scan is fine across ecosystems, 422 within one
    assert code(post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": "crane", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "crane", "package": "libz", "version": "1.0.0"}]}, SCANNER)) \
        == (422, "validation_failed")
    assert code(post("/deployments/d1/scans", {"day": 0, "packages": [
        {"package": "zzz", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "zzz", "version": "1.0.0"}]}, SCANNER)) \
        == (422, "validation_failed")


def test_exposures_ecosystem_filter():
    for eco, v in (("plain", "1.0.0"), ("wren", "1.0.0"), ("heron", "1.0"), ("crane", "1.0")):
        rel(eco, "p", v)
        adv(f"A-{eco}", eco, "p", [{"introduced": None, "fixed": None}])
    scan("d1", [("plain", "p", "1.0.0"), ("wren", "p", "1.0.0"), ("heron", "p", "1.0"),
                ("crane", "p", "1.0")])
    assert len(exposures()) == 4
    for eco in ("plain", "wren", "heron", "crane"):
        got = exposures(ecosystem=eco)
        assert [(x["advisory_id"], x["ecosystem"]) for x in got] == [(f"A-{eco}", eco)]
    for bad in ("pip", "", "WREN"):
        assert code(get("/exposures", ecosystem=bad)) == (422, "validation_failed"), bad
    assert [x["advisory_id"] for x in ok(get("/exposures", token=T1, ecosystem="crane"),
                                         200)["exposures"]] == ["A-crane"]


# ---- version grammars ---------------------------------------------------------------------

GOOD = {
    "plain": ["0.0.0", "999999999.0.1"],
    "wren": ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7", "1.0.0-0",
             "1.0.0-x-y.Z-9", "1.0.0+001", "1.0.0--", "1.0.0-" + "a" * 58],
    "heron": ["2", "2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0", "1.2.3.4.5",
              "0!0", "1.0a0", "1.0b9"],
    "crane": ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "001.2", "1.0~", "1a", "1-a.b+c~",
              "0:1", "1.000000001"],
}
BAD = {
    "plain": ["1.0", "01.0.0", "1.0.0-rc1", "1.0.0+b", "1234567890.0.0"],
    "wren": ["1.0", "01.0.0", "1.0.0-", "1.0.0-01", "1.0.0-a..b", "1.0.0+", "1.0.0-a_b",
             "v1.0.0", "1.0.0-rc.1+", "1.0.0+a+b", "1.0.0-" + "a" * 59, "1.0.0 ",
             "1.0.0-é"],
    "heron": ["1.2.3.4.5.6", "1.0rc", "1.0-rc1", "1.0.rc1", "1.0a1.post1", "01.0", "1!",
              "!1.0", "1.0.post", "1.0dev0", "1.0post1", "1.0.a1", "01!1.0", "1.0c1",
              "1.0RC1", "", "a1.0"],
    "crane": ["a1.0", "1.0-", "1.0-1-2", "1:", ":1.0", "01:1.0", "1.0 ", "1.0_1",
              "1234567890.0", "1.0-1234567890", "-1", "1.0:1", "~1", "1" * 65],
}


@pytest.mark.parametrize("eco,v", [(e, v) for e, vs in GOOD.items() for v in vs])
def test_grammar_accepts(eco, v):
    r = ok(post("/releases", {"ecosystem": eco, "package": "g", "version": v, "day": 0},
                FEED), 201)
    assert r["release"]["version"] == v                      # as written


@pytest.mark.parametrize("eco,v", [(e, v) for e, vs in BAD.items() for v in vs])
def test_grammar_rejects(eco, v):
    assert code(post("/releases", {"ecosystem": eco, "package": "g", "version": v, "day": 0},
                     FEED)) == (422, "validation_failed")


def test_range_bounds_in_advisory_ecosystem():
    r = post("/advisories", {"advisory_id": "A", "ecosystem": "heron", "package": "p",
                             "ranges": [{"introduced": None, "fixed": "1.0-1"}],
                             "severity": 1, "likelihood": 0, "day": 0}, FEED)
    assert code(r) == (422, "validation_failed")
    r = post("/advisories", {"advisory_id": "A", "ecosystem": "crane", "package": "p",
                             "ranges": [{"introduced": "2.0", "fixed": "1.0"}],
                             "severity": 1, "likelihood": 0, "day": 0}, FEED)
    assert code(r) == (422, "validation_failed")            # introduced not older than fixed
    r = post("/advisories", {"advisory_id": "A", "ecosystem": "heron", "package": "p",
                             "ranges": [{"introduced": "2.0", "fixed": "2.0.0"}],
                             "severity": 1, "likelihood": 0, "day": 0}, FEED)
    assert code(r) == (422, "validation_failed")            # same version written two ways
    a = adv("B", "wren", "p", [{"introduced": "1.0.0-rc.1+x", "fixed": "1.0.0"}])
    assert a["advisory"]["ranges"] == [{"introduced": "1.0.0-rc.1+x", "fixed": "1.0.0"}]


# ---- version orders -----------------------------------------------------------------------

OLDER_NEWER = [
    ("plain", "1.9.0", "1.10.0"),
    ("wren", "1.0.0-alpha", "1.0.0-alpha.1"),
    ("wren", "1.0.0-alpha.beta", "1.0.0-alpha.1"),   # numeric newer
    ("wren", "1.0.0-alpha.beta", "1.0.0-beta"),
    ("wren", "1.0.0-beta.2", "1.0.0-beta.11"),
    ("wren", "1.0.0-beta.11", "1.0.0-rc.1"),
    ("wren", "1.0.0-rc.1", "1.0.0"),
    ("wren", "1.0.0-alpha", "1.0.0-1"),          # numeric newer than alphanumeric
    ("wren", "1.0.0-B", "1.0.0-a"),              # strings compare by character
    ("wren", "1.0.0-rc.1", "1.0.0-rc.1.0"),      # longer is newer
    ("wren", "1.9.9", "1.10.0-alpha"),
    ("wren", "2.0.0-rc.9", "2.0.0-rc.10"),
    ("heron", "1.0.dev0", "1.0a1"),
    ("heron", "1.0a1", "1.0b1"),
    ("heron", "1.0b1", "1.0rc1"),
    ("heron", "1.0rc1", "1.0"),
    ("heron", "1.0", "1.0.post1"),
    ("heron", "1.0a2", "1.0a10"),
    ("heron", "1.0.post1", "1.0.1.dev0"),
    ("heron", "9.9", "1!0.1"),
    ("heron", "1.9", "1.10"),
    ("heron", "2.0", "2.0.0.1"),
    ("crane", "1.0~rc1", "1.0"),
    ("crane", "1.0~~", "1.0~"),
    ("crane", "1.0", "1.0a"),
    ("crane", "1.0a", "1.0.1"),
    ("crane", "1.0.1", "1.0+1"),
    ("crane", "1.0Z", "1.0a"),
    ("crane", "1.0-1", "1.0-2"),
    ("crane", "1.0-9", "1.0-10"),
    ("crane", "9.9", "1:0.1"),
    ("crane", "1.2", "1.10"),
    ("crane", "1.0~rc1-9", "1.0-1"),
    ("crane", "1.0", "1.0-1"),
]


@pytest.mark.parametrize("eco,older,newer", OLDER_NEWER)
def test_order(eco, older, newer):
    rel(eco, "o", older, newer)
    adv("A", eco, "o", [{"introduced": None, "fixed": newer}])
    adv("B", eco, "o", [{"introduced": newer, "fixed": None}])
    scan("d1", [(eco, "o", older)])
    scan("d2", [(eco, "o", newer)])
    assert sorted((x["deployment_id"], x["advisory_id"]) for x in exposures()) == \
        [("d1", "A"), ("d2", "B")]
    # the plan upgrades d1 to newer, never d2 to older
    up = plan(0, 5)["upgrades"]
    assert [(u["deployment_id"], u["ecosystem"], u["package"], u["version"]) for u in up] == \
        [("d1", eco, "o", newer)]


SAME = [
    ("heron", "2.0", "2.0.0"), ("heron", "2.0", "0!2.0"), ("heron", "1.0rc1", "1.0.0rc1"),
    ("wren", "1.0.0", "1.0.0+b1"), ("wren", "1.0.0-rc.1+a", "1.0.0-rc.1+b"),
    ("crane", "1.01-1", "1.1-1"), ("crane", "1.0", "1.0-0"), ("crane", "0:1.0", "1.0"),
    ("crane", "1.0-00", "1.0"),
]


@pytest.mark.parametrize("eco,a,b", SAME)
def test_same_version_written_two_ways(eco, a, b):
    rel(eco, "s", a)
    assert code(post("/releases", {"ecosystem": eco, "package": "s", "version": b, "day": 0},
                     FEED)) == (409, "already_released")
    d = scan("d1", [(eco, "s", b)])["deployment"]               # b is a released version
    assert d["packages"][0]["version"] == b                     # as the scan wrote it
    adv("A", eco, "s", [{"introduced": a, "fixed": None}])      # b is inside [a, ...)
    e = exposures()
    assert [(x["deployment_id"], x["version"]) for x in e] == [("d1", b)]
    adv("B", eco, "s", [{"introduced": None, "fixed": b}])      # a is not inside (.., b)
    assert [x["advisory_id"] for x in exposures()] == ["A"]


def test_version_as_written_in_plan_and_exposure():
    rel("heron", "h", "1.0", "2.0.0")
    adv("A", "heron", "h", [{"introduced": None, "fixed": "2"}])
    scan("d1", [("heron", "h", "1.0.0.0")])
    assert exposures()[0]["version"] == "1.0.0.0"
    up = plan(0, 1)["upgrades"]
    assert len(up) == 1 and up[0]["deployment_id"] == "d1"
    assert up[0]["version"] == "2.0.0"            # names the release as it was released


# ---- plans: slots shared ------------------------------------------------------------------

def test_shared_slots_non_plain_and_plain_each():
    rel("crane", "q", "1.0-1", "1.0-2")
    adv("A", "crane", "q", [{"introduced": None, "fixed": "1.0-2"}])
    rel("plain", "p", "1.0.0", "1.1.0")
    adv("P", "plain", "p", [{"introduced": None, "fixed": "1.1.0"}], sev=1)
    for d in ("d1", "d2", "d3"):
        scan(d, [("crane", "q", "1.0-1"), ("plain", "p", "1.0.0")])
    up = plan(0, 2)["upgrades"]
    crane = sorted(u["deployment_id"] for u in up if u["ecosystem"] == "crane")
    plain = [u for u in up if u["ecosystem"] == "plain"]
    assert crane == ["d1", "d2", "d3"] and len(plain) == 1     # 1 shared + 1 plain = 2 slots
    up = plan(7, 4)["upgrades"]                                # nothing ran yet: all again
    assert len([u for u in up if u["ecosystem"] == "plain"]) == 3
    assert len([u for u in up if u["ecosystem"] == "crane"]) == 3


def test_rule4_counts_slots_free_additions_taken():
    """Slots 1: once the shared crane upgrade is on the plan, every deployment it would also
    close goes on free; a plan that stops at one upgrade breaks rule 4."""
    rel("wren", "w", "1.0.0", "2.0.0")
    adv("A", "wren", "w", [{"introduced": None, "fixed": "2.0.0"}], sev=90)
    for i, d in enumerate(("d1", "d2", "d3", "d4", "d5")):
        scan(d, [("wren", "w", "1.0.0")])
    up = plan(0, 1)["upgrades"]
    assert sorted(u["deployment_id"] for u in up) == ["d1", "d2", "d3", "d4", "d5"]
    assert {u["version"] for u in up} == {"2.0.0"}


def test_slots_zero_and_one_per_deployment_package():
    rel("heron", "h", "1.0", "1.1", "1.2")
    adv("A", "heron", "h", [{"introduced": None, "fixed": "1.1"}], sev=90)
    adv("B", "heron", "h", [{"introduced": None, "fixed": "1.2"}], sev=10)
    scan("d1", [("heron", "h", "1.0")])
    assert plan(0, 0)["upgrades"] == []
    up = plan(1, 5)["upgrades"]
    assert len(up) == 1 and up[0]["deployment_id"] == "d1"


# ---- yanks --------------------------------------------------------------------------------

def test_yank_answers_release_as_released_and_errors():
    rel("heron", "libz", "2.0", "2.1")
    r = ok(post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.0.0",
                           "day": 1}, FEED, key="y1"), 200)
    assert r == {"yank": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 1}}
    again = post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.0.0",
                            "day": 1}, FEED, key="y1")
    assert (again.status_code, again.json()) == (200, r)
    assert code(post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "2",
                                "day": 1}, FEED)) == (409, "already_yanked")
    assert code(post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "3.0",
                                "day": 1}, FEED)) == (409, "unknown_release")
    assert code(post("/yanks", {"ecosystem": "crane", "package": "libz", "version": "2.0",
                                "day": 1}, FEED)) == (409, "unknown_release")
    assert code(post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "x",
                                "day": 1}, FEED)) == (422, "validation_failed")
    assert code(post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.1",
                                "day": 1, "x": 1}, FEED)) == (422, "validation_failed")
    assert code(post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.1",
                                "day": 1}, OPS)) == (403, "forbidden")
    assert code(post("/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.1",
                                "day": 0}, FEED)) == (409, "stale_time")
    assert code(C.post("/yanks", json={"ecosystem": "heron", "package": "libz",
                                       "version": "2.1", "day": 1},
                       headers={"Authorization": f"Bearer {FEED}"})) == (422,
                                                                          "validation_failed")
    rel("plain", "p0", "1.0.0", day=1)
    r = ok(post("/yanks", {"package": "p0", "version": "1.0.0", "day": 1}, FEED), 200)
    assert r["yank"]["ecosystem"] == "plain"


def test_yanked_release_never_planned_but_scannable():
    rel("wren", "libz", "1.0.0", "1.1.0", "1.2.0")
    adv("A", "wren", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d1", [("wren", "libz", "1.0.0")])
    ok(post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0+meta",
                       "day": 0}, FEED), 200)
    up = plan(0, 2)["upgrades"]
    assert [(u["deployment_id"], u["version"]) for u in up] == [("d1", "1.2.0")]
    d = scan("d2", [("wren", "libz", "1.1.0")], day=1)["deployment"]
    assert d["packages"][0]["version"] == "1.1.0"
    ok(post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.2.0",
                       "day": 1}, FEED), 200)
    assert plan(1, 2)["upgrades"] == []          # no non-yanked closer left: rule 4 allows 0


# ---- freezes ------------------------------------------------------------------------------

def test_freeze_validation_and_callers():
    body = {"deployment_id": "d1", "from": 1, "until": 3, "day": 0}
    r = ok(post("/freezes", body, T1, key="f1"), 201)
    assert r == {"freeze": body}
    again = post("/freezes", body, T1, key="f1")
    assert (again.status_code, again.json()) == (201, r)
    ok(post("/freezes", {**body, "deployment_id": "d2"}, OPS), 201)
    assert code(post("/freezes", {**body, "deployment_id": "d2"}, T1)) == (404, "not_found")
    assert code(post("/freezes", {**body, "deployment_id": "zz"}, OPS)) == (404, "not_found")
    assert code(post("/freezes", body, FEED)) == (403, "forbidden")
    assert code(post("/freezes", body, SCANNER)) == (403, "forbidden")
    for bad in ({"from": 0, "until": 0, "day": 1}, {"from": 3, "until": 2, "day": 0},
                {"from": -1, "until": 2, "day": 0}, {"from": 1, "day": 0},
                {"from": 1, "until": 2, "day": 0, "x": 1}, {"from": "1", "until": 2, "day": 0}):
        assert code(post("/freezes", {"deployment_id": "d1", **bad}, OPS)) == \
            (422, "validation_failed"), bad
    ok(post("/freezes", {"deployment_id": "d1", "from": 5, "until": 5, "day": 5}, OPS), 201)
    assert code(post("/freezes", {"deployment_id": "d1", "from": 5, "until": 6, "day": 4},
                     OPS)) == (409, "stale_time")


def test_frozen_days_have_no_upgrade():
    rel("heron", "h", "1.0", "2.0")
    adv("A", "heron", "h", [{"introduced": None, "fixed": "2.0"}])
    for d in ("d1", "d2"):
        scan(d, [("heron", "h", "1.0")])
    ok(post("/freezes", {"deployment_id": "d1", "from": 1, "until": 2, "day": 0}, T1), 201)
    ok(post("/freezes", {"deployment_id": "d1", "from": 4, "until": 4, "day": 0}, OPS), 201)
    got = {}
    for day in range(0, 6):
        got[day] = sorted(u["deployment_id"] for u in plan(day, 5)["upgrades"])
    assert got == {0: ["d1", "d2"], 1: ["d2"], 2: ["d2"], 3: ["d1", "d2"], 4: ["d2"],
                   5: ["d1", "d2"]}


# ---- state transfer and restart -----------------------------------------------------------

def test_export_import_round_trip_with_new_state():
    rel("wren", "w", "1.0.0", "1.1.0", "1.2.0")
    adv("A", "wren", "w", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d1", [("wren", "w", "1.0.0+x")])
    yk = post("/yanks", {"ecosystem": "wren", "package": "w", "version": "1.1.0", "day": 0},
              FEED, key="yk")
    fz = post("/freezes", {"deployment_id": "d2", "from": 1, "until": 9, "day": 0}, OPS,
              key="fz")
    doc = C.get("/_test/export")
    assert doc.status_code == 200
    doc = doc.json()
    snap = (exposures(), ok(get("/summary"), 200), ok(get("/deployments/d1"), 200))
    assert C.post("/_test/reset", json=fleet()).status_code == 204
    assert C.post("/_test/import", json=doc).status_code == 204
    assert (exposures(), ok(get("/summary"), 200), ok(get("/deployments/d1"), 200)) == snap
    again = post("/yanks", {"ecosystem": "wren", "package": "w", "version": "1.1.0", "day": 0},
                 FEED, key="yk")
    assert (again.status_code, again.json()) == (yk.status_code, yk.json())
    again = post("/freezes", {"deployment_id": "d2", "from": 1, "until": 9, "day": 0}, OPS,
                 key="fz")
    assert (again.status_code, again.json()) == (fz.status_code, fz.json())
    assert code(post("/yanks", {"ecosystem": "wren", "package": "w", "version": "1.1.0",
                                "day": 0}, FEED)) == (409, "already_yanked")
    scan("d2", [("wren", "w", "1.0.0")])
    up = plan(1, 5)["upgrades"]          # d2 frozen, 1.1.0 yanked -> d1 to 1.2.0 only
    assert [(u["deployment_id"], u["version"]) for u in up] == [("d1", "1.2.0")]


def test_new_state_survives_sigkill():
    assert CONTAINER, "set CONTAINER for the restart check"
    rel("crane", "c", "1.0-1", "1.0-2", "1.0-3")
    adv("A", "crane", "c", [{"introduced": None, "fixed": "1.0-2"}])
    scan("d1", [("crane", "c", "01.0-1")])
    scan("d2", [("crane", "c", "1.0-1")])
    yk = post("/yanks", {"ecosystem": "crane", "package": "c", "version": "1.0-02", "day": 0},
              FEED, key="yk")
    ok(post("/freezes", {"deployment_id": "d2", "from": 0, "until": 3, "day": 0}, OPS), 201)
    before = (exposures(), ok(get("/deployments/d1"), 200))
    subprocess.run(["docker", "kill", CONTAINER], check=True, capture_output=True)
    subprocess.run(["docker", "start", CONTAINER], check=True, capture_output=True)
    global C
    C.close()
    C = httpx.Client(base_url=URL, timeout=10)
    deadline = time.monotonic() + 60
    while True:
        try:
            if C.get("/health", timeout=2).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        assert time.monotonic() < deadline
        time.sleep(0.25)
    assert (exposures(), ok(get("/deployments/d1"), 200)) == before
    again = post("/yanks", {"ecosystem": "crane", "package": "c", "version": "1.0-02",
                            "day": 0}, FEED, key="yk")
    assert (again.status_code, again.json()) == (yk.status_code, yk.json())
    up = plan(0, 5)["upgrades"]
    assert [(u["deployment_id"], u["version"]) for u in up] == [("d1", "1.0-3")]
