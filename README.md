# Exposure — built by a three-seat band

This repository is the output of a three-seat agent band working in one Band room.
A human pasted one task message per stage; every line of code under `stage-N/` was
written, reviewed and committed by the seats.

## What is here

| Path | What it is |
|---|---|
| `stage-1/` … `stage-4/` | The service, one self-contained folder per stage. Each has its own `Dockerfile` and `RUN.md`. |
| `mandates/` | The standing instructions of each seat. They describe how the factory works, not this challenge. |
| `FACTORY.md` | How the factory is set up, why, what failed, what it cost. |
| `room.json` | The full, unedited Band room log of the run. |
| `usage.json` | Token usage of the three seats, written by `harness usage`. |

## Run a stage

Each stage runs the same way. From the stage folder:

```sh
docker build -t exposure-stage-4 .
docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-4
```

Then:

```sh
curl http://localhost:8080/health
```

From stage 2 on, the operations dashboard is at `http://localhost:8080/dashboard`.
The service needs no network at run time and nothing is fetched after the build.
See each folder's `RUN.md` for the exact commands of that stage.

## The band

| Seat | Role | Harness | Model |
|---|---|---|---|
| `express-lead` | Planner: breaks the job into work items, sets acceptance checks, makes the final call | Claude Code | claude-opus-5-5 |
| `express-author` | Builder: writes all code, one work item at a time | Claude Code | claude-opus-5-5 |
| `express-reviewer` | Checker: re-runs every check from a clean checkout, accepts or rejects | Claude Code | claude-opus-5-5 |

## Result of the shipped checks

Run from a fresh clone with
`python -m harness run --track exposure --repo . --all --mode isolated`:

| Stage | Shipped checks passed | Reviewed revision (stage closed at) |
|---|---|---|
| 1 | 8 / 8 | `0d2e447a198cb289407d01e4411c7a776c64d07b` |
| 2 | 12 / 12 | `e1a7aeac26e79c017954e324d53b4ad5da698957` |
| 3 | 6 / 6 | `8930fe2adbbaddd567cb28e25a1f6902a10c358f` |
| 4 | 6 / 6 | `dc059abe16a53653a4063ecd4a790b9b236acf8e` |

The harness prints "highest contiguous stage: 4, claimed stage: 4". The shipped checks
are a subset of the judged ones (3–9% of the graded suite for stages 1–3, by the
Planner's count);
this table claims nothing beyond them.

Besides the shipped checks, the Checker wrote and committed its own suites under each
`stage-N/checks/`. Its final count at `dc059ab`, from a fresh clone in a 2 CPU / 3 GiB
container: 333 passed, 1 failed, 2 skipped. The one failure is a stage-2 test that
expects the stage-2 release record; stage 3 adds a `requires` field to that record, and
the Planner ruled it not a regression. The two skips only apply while plans equal the
starting policy, which the improved planner no longer follows.

Gain over each stage's starting policy on held-back quarters (Checker's oracle, mean of
three seeds): stage 1 50.72%, stage 2 62.56%, stage 3 74.74%, stage 4 72.25%.

## Known limits

From the Planner's final summary at stage 4:

1. `stage-1/` and `stage-2/` keep a 64 MiB request-body cap, so neither can re-import its
   own export at 180 days of history. It is fixed from `stage-3/` on; earlier folders
   stay unchanged by instruction.
2. From stage 3 on, the rule-4 set search is bounded at 5,000 evaluations. A requirement
   graph needing more could miss a set. No graph within the stated limits has shown it.
3. The stage-4 planner re-plans upgrades that are done but not yet scanned (5.7% of
   slots). This is room for improvement that was not taken.
4. Merge commit `2d36577` is authored by the machine default `okle42`, not a seat name.
   It was left unrewritten by ruling (history is not rewritten).
5. Request headroom is thin: the worst read with 50 requests in flight was 0.884 s
   against the 1 s limit.
- The dashboard is plain and functional. The Checker's `dashboard_check.py` passes at
  375 px and 1440 px widths.
