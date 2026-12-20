# Exposure — built by a three-seat band

> DRAFT (2026-12-15). Numbers below come from the rehearsal run. Replace every
> `[UPDATE]` marker with the values of the run you actually submit.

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

| Stage | Shipped checks passed | Reviewed revision |
|---|---|---|
| 1 | 8 / 8 `[UPDATE]` | `[UPDATE]` |
| 2 | 12 / 12 `[UPDATE]` | `[UPDATE]` |
| 3 | 6 / 6 `[UPDATE]` | `[UPDATE]` |
| 4 | 6 / 6 `[UPDATE]` | `[UPDATE]` |

The shipped checks are a subset of the judged ones; this table claims nothing beyond them.

## Known limits

- The dashboard is functional and plain: one table, no pagination beyond the first 50
  rows, and it is not laid out for narrow screens.
- `[UPDATE]` anything the Planner's final summary lists as missing.
