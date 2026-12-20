# FACTORY

> DRAFT (2026-12-15). Facts and numbers are from the rehearsal run and are marked
> `[REHEARSAL]`. Replace them with the submitted run's values. Lines marked
> `[CONFIRM]` are the drafter's reading of the evidence and need the team's confirmation.

## 1. The factory in one paragraph

Three seats in one Band room: a Planner, a Builder and a Checker. The human pastes the
job; after that the seats talk only to each other. The Planner never writes code, the
Checker never fixes code, and the Builder never accepts its own work. Work moves as
numbered work items (WI-1, WI-2, …), each with a "Done when" list of checks. Nothing is
accepted on a working tree: the Builder commits, names the full revision, and the Checker
re-runs everything from a clean checkout of exactly that revision.

## 2. Seats and ownership

| Seat (Band handle) | Owns | Must not |
|---|---|---|
| Planner (`express-lead`) | Work breakdown, acceptance checks, order of work, rulings on ambiguity, the final "done" call | Write product code; rewrite the Builder's code |
| Builder (`express-author`) | All source, build files and container setup; running build and tests before every handoff | Start a work item without "Done when"; work outside the current item |
| Checker (`express-reviewer`) | Running every "Done when" check plus the whole earlier suite; the clean-container check; accept / reject | Fix code; change acceptance criteria; accept on trust or on a partial run |

All three run on Claude Code with `claude-opus-5-5`. Each mandate file is in `mandates/`
and is the complete instruction text the seat received.

## 3. Standing it up

1. Install Band Desktop and Claude Code. Create three agents in Band with the handles
   above and paste the matching file from `mandates/` as each agent's instructions.
2. Start every seat with an empty Claude Code configuration folder, so that no personal
   instructions, memory, skills or hooks leak into a seat:

   ```sh
   export CLAUDE_CONFIG_DIR=/path/to/empty/folder
   export ANTHROPIC_MODEL=claude-opus-5-5
   ```

   Start the seats from a working directory that has no `CLAUDE.md` in it or in any
   parent folder. Claude Code reads instruction files up the directory tree, and the
   empty configuration folder does not stop that. `[CONFIRM]` see section 7.
3. Create an empty result repository and give all three seats access to it.
4. Open one new room, add the three seats, and paste the stage's task as one message.
   Do not answer questions, nudge or re-run. The mandates tell the seats never to wait
   for a human.
5. When the Planner posts its final summary, download the full session as `room.json`
   and run `python -m harness usage <workspace> --home <config folder> --out usage.json`.

## 4. Design choices and why

- **Three seats, hard role walls.** A seat that both builds and judges will pass its own
  work. Splitting "writes", "decides what done means" and "verifies" puts every claim in
  front of someone who did not make it.
- **A handoff carries the governing text in full.** The Planner pastes the unedited
  passage of the job into each work item. Summaries lose limits and examples; the Builder
  then builds to the summary, and the Checker checks the same summary.
- **Missing detail is looked up, never invented.** A seat that lacks a detail goes back
  to the job message and quotes it. This stops three seats from agreeing on a guess.
- **Review happens on a committed revision.** The handoff names the full commit hash.
  "It works on my tree" cannot be reviewed, and the room log then ties every acceptance
  to a commit a judge can check out.
- **Every commit carries the seat's name.** Git history shows which seat wrote what.
- **One stage at a time, in order, without waiting.** After a stage is reviewed the
  Planner posts one message with the stage and its reviewed revision, then carries on.
  `[CONFIRM]` This rule was added after a practice run stopped at the end of stage 1.
- **One message per event.** No status reposts, no confirming a confirmation. Every
  mention wakes a seat and spends a turn.
- **Ambiguity is ruled, written down, and work continues.** The Planner picks the
  simplest reading that satisfies the stated tests and records it in the room.
- **Limits are measured early, at the job's own number.** `[CONFIRM]` added after the
  second rehearsal, not yet proven in a run. The Planner writes every stated limit into
  the first work item it applies to; the Builder measures at the largest allowed size
  before handing off; the Checker times on a quiet machine and treats a slow reading
  that does not repeat as noise. In the second rehearsal 381 of 720 working minutes went
  to speed and memory fixes found only after a stage's features were all built.
- **A number to improve is worked on, not just beaten.** `[CONFIRM]` also new. The
  Checker builds the measuring tool at the start of a stage; after the feature items the
  Builder breaks the number down by cause, tries at least two approaches and reports
  every attempt. In the second rehearsal the stage-4 planner was left unchanged because
  it already beat the starting policy.
- **The Checker's tools are committed.** `[CONFIRM]` also new. Probes and measuring
  tools live in a `checks/` folder beside the work, under the Checker's name, so the
  repository shows two seats' work and the next developer can rerun the checks.
- **Bounded retries.** Three rejections of one item trigger one re-plan into smaller
  items; if that fails the item is listed as not done and the run moves on.

## 5. How the factory catches a bad result

The Checker does not read the Builder's report; it runs the commands itself, from a clean
checkout, in a container with no outbound network, and it also runs checks the task never
asked for. Two real rejections from the rehearsal run `[REHEARSAL]`:

| Stage | What the Builder handed over | What the Checker found | Outcome |
|---|---|---|---|
| 1 | All shipped checks green | Under 50 concurrent readers the slowest summary read took 4.0 s | Rejected, fixed, re-reviewed, accepted |
| 4 | All shipped checks green | A 180-day soak in a 2 CPU / 3 GiB container grew about 21 MiB of memory per day and was killed around day 145; slowest request 1.004 s | Rejected, fixed in 31 minutes, accepted |

From the second rehearsal `[REHEARSAL]` (four stages; 7 rejections in the room log, plus one blocking finding raised at a stage's closing run):

| Stage | What the Builder handed over | What the Checker found | Outcome |
|---|---|---|---|
| 3 | Shipped checks green; quarters played at 0.06 s per request | On requirement graphs the spec allows but the sample quarters do not contain, a plan took 1.85 to 3.62 s against the 1 s limit | Rejected, search bounded, accepted |
| 3 | Same | A full-volume plan was killed for memory in a 3 GiB container | Rejected, fixed in 14 minutes, accepted |
| 4 | Shipped checks green | 50 concurrent reads of past state took 1.8 to 2.0 s | Rejected, fixed, accepted |
| 4 | The fix for the row above | The fix let a client that stopped reading an export hold the lock for every other request | Rejected, fixed in 8 minutes, accepted |

The first re-ran soak below is from the first rehearsal. We re-ran the stage-4 soak ourselves after the run, outside the band, on both revisions:
the rejected revision was killed for memory after day 140 (peak 2,910 MiB); the accepted
revision finished all 180 days with a peak of 1,147 MiB, slowest daily request 0.149 s,
zero errors, and an identical summary before and after a restart. The soak is light
(15 scans and 48 reads per simulated day), so it shows the leak is gone, not that the
service holds under a heavier load.

A work item that passes its own checks but breaks an earlier stage is rejected, and a
test that was skipped, deleted or weakened counts as a failure.

## 6. What we tried that failed

- **Smaller model on every seat.** The first practice runs used `claude-sonnet-5-5`
  (7 sessions, 55 k output tokens). `[CONFIRM]` why the team moved to `claude-opus-5-5`.
- **Mandates without run rules.** The first mandate set had no "Run rules" block.
  `[CONFIRM]` Seats waited on a human, summarised the job when handing off, and stopped
  after one stage; the block at the top of every mandate is the fix for each of these.
- **One subscription for three seats.** In the rehearsal the Builder hit the plan's
  5-hour usage limit in the middle of stage 4 and the room sat idle for about 7 hours
  `[REHEARSAL]`. Delivery time is read from the room log, so a pause like this counts.
  Start the submitted run right after a limit reset, or give the Builder its own quota.
- **Measuring speed after the features.** In the second rehearsal every speed and memory
  defect was found after the stage's last feature was handed over: 134 of 220 minutes in
  stage 3 and 247 of 395 in stage 4 were rework and re-review. One re-review alone took
  162 minutes, about two hours of it chasing a slow reading that turned out to be the
  loaded host, not the service.
- **A bar tighter than the job's.** The Planner added a 0.8 s margin under the job's 1 s
  limit, which caused one more rejection. The mandates now forbid a tighter bar.
- **Four stages in one usage window.** Stage by stage the second rehearsal used 234 k,
  217 k, 641 k and 555 k output tokens; the Builder hit the 5-hour limit at about 868 k,
  in stage 3. One stage per room, started at a fresh window, is the plan for the
  submitted run.
- **Stopping at a limit needs a human.** After the limit reset, no seat resumed on its
  own; one human message was needed to restart stage 4. That message makes the rehearsal
  room unusable as a submission. `[CONFIRM]` whether a mandate rule can cover this.

## 7. Known gaps in the setup

- In the rehearsal the seats ran with an empty `CLAUDE_CONFIG_DIR`, an empty memory
  folder and no personal hooks, but their working directory was under the operator's
  home folder, and Claude Code still loaded one instruction file from a parent folder
  (a rule about reply language). It is not part of `mandates/`. For the submitted run
  the seats must be started where no such file is reachable, or that text must be added
  to every mandate.
- `Effort:` is blank in all three mandates because the seats ran at the harness default.
- Latency margin at stage 3 is thin. Under the Checker's load probe (50 requests in
  flight, slots=1000, 2 vCPU / 3 GiB container) the slowest stage-3 request took
  0.927 s against the spec's 1 s limit. The Builder measured the planner's choice
  budget (the largest quarter used 33,152 of 60,000) and chose to keep it, reporting the
  reading as within limit with little margin. On a slower judge host a quarter could
  lose its score on time alone. `[UPDATE]` with the final stage-3/stage-4 readings.
- Submitted run (room started 2026-12-19 22:45): the seats' working directory was
  under `/Users/Shared/`, outside the operator's home folder; no `CLAUDE.md` or
  `AGENTS.md` exists in that path or its parents, and the seats used a separate, empty
  `CLAUDE_CONFIG_DIR`. The parent-folder instruction file noted above was therefore not
  reachable in the submitted run.

## 8. Measured cost and time `[REHEARSAL]`

Second rehearsal, four stages in one room (mandates before the "limits early" rules):

| Measure | Value | Source |
|---|---|---|
| Seats | 3, all `claude-opus-5-5` | `usage.json` |
| Output tokens | 1,646,704 | `usage.json` |
| Input tokens (uncached) | 3,998 | `usage.json` |
| Cache write tokens | 4,982,684 | `usage.json` |
| Cache read tokens | 378,573,184 | `usage.json` |
| Output tokens by seat | Builder 67%, Checker 27%, Planner 6% | session logs |
| Working time | about 12 h 03 min | room log, excluding the idle gap |
| Wall time, first to last seat message | about 15 h 20 min | room log, includes a 3 h 17 min stop at the usage limit |
| Verdicts | 7 rejections, 25 acceptances | room log |
| Commits | 35, all by the Builder | `git shortlog` |
| Human messages after the task | 1 (not allowed in a submitted run) | room log |

Stage closing times, room started 01:13 local: stage 1 at 02:21 (68 min), stage 2 at
02:59 (37 min), stage 3 at 09:57 (220 working minutes), stage 4 at 16:32 (395 minutes).

Our own measurement of the result, outside the band: on three sample quarters per stage,
the loss fell 51.5%, 60.8%, 63.3% and 57.1% of the way from the starting policy to zero
(stages 1 to 4). The held quarters the judges play are different.

The first rehearsal (an earlier mandate set, one room) used 595,456 output tokens and
about 2 h 33 min of working time, with 2 rejections.

## 9. What we would change next

- Give the Checker a fixed, heavier soak profile, so load claims do not depend on a
  script written during the run.
- Have the Planner state a time and usage budget per stage, so a seat near its limit
  hands off instead of stopping silently.
