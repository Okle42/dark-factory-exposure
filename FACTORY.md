# FACTORY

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
   empty configuration folder does not stop that. See section 7.
3. Create an empty result repository and give all three seats access to it.
4. Open one new room and add the three seats. For each stage, paste that stage's task
   as one message to the Planner, and wait for the Planner to close the stage before
   pasting the next one. Between those messages, send nothing: do not answer questions,
   nudge or re-run. The mandates tell the seats never to wait for a human. In the
   submitted run the room received exactly four human messages, one per stage.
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
  This rule was added after a practice run stopped at the end of stage 1.
- **One message per event.** No status reposts, no confirming a confirmation. Every
  mention wakes a seat and spends a turn.
- **Ambiguity is ruled, written down, and work continues.** The Planner picks the
  simplest reading that satisfies the stated tests and records it in the room.
- **Limits are measured early, at the job's own number.** Added after the second
  rehearsal. The Planner writes every stated limit into
  the first work item it applies to; the Builder measures at the largest allowed size
  before handing off; the Checker times on a quiet machine and treats a slow reading
  that does not repeat as noise. In the second rehearsal 381 of 720 working minutes went
  to speed and memory fixes found only after a stage's features were all built. In the
  submitted run the Checker committed its load probe at the start of stages 3 and 4
  (WI-M3, WI-M4), and both limit findings of the run (R1 and R2 below) came from it
  before the stage closed.
- **A number to improve is worked on, not just beaten.** Also new. The
  Checker builds the measuring tool at the start of a stage; after the feature items the
  Builder breaks the number down by cause, tries at least two approaches and reports
  every attempt. In the second rehearsal the stage-4 planner was left unchanged because
  it already beat the starting policy. In the submitted run the held-back gain rose from
  50.72% (stage 1) to 62.56% and 74.74%, then 72.25% in stage 4, where the Builder's
  breakdown attributed the drop to stage 4's world (failed upgrades, unavailable teams,
  late scans) rather than to the planner.
- **The Checker's tools are committed.** Also new. Probes and measuring
  tools live in a `checks/` folder beside the work, under the Checker's name, so the
  repository shows two seats' work and the next developer can rerun the checks. In the
  submitted run 14 of 48 commits are the Checker's.
- **Bounded retries.** Three rejections of one item trigger one re-plan into smaller
  items; if that fails the item is listed as not done and the run moves on.

## 5. How the factory catches a bad result

The Checker does not read the Builder's report; it runs the commands itself, from a clean
checkout, in a container with no outbound network, and it also runs checks the task never
asked for.

From the submitted run (room started 2026-12-19 22:38 Taiwan time; 1 rejection and 15
acceptances in the room log, plus one blocking finding ruled by the Planner and one
fault found in the Checker's own tool):

| Stage | What the Builder handed over | What the Checker found | Outcome |
|---|---|---|---|
| 3 | WI-8, all its checks green | Its load probe filled 180 days of history at the data limit: the export was 114.7 MB, and importing that same document failed with 422 because of a 64 MiB body cap carried from stage 1 (R1) | Planner ruled it blocking; fixed in stage 3 under WI-10 (a 180-day export became 14.1 MB, re-imported in 0.552 s) |
| 3 | WI-9, shipped checks green, policy oracle matched on all quarters | On requirement clusters of 4 to 10 packages, the slots=1000 plan made fewer upgrades than a slots=4 plan and left 73 deployments with no upgrade (R2: breaks rule 4) | Rejected at 08:27, fixed, accepted at 11:49 |
| 3 | Checker's own oracle | The Builder found the oracle's result depended on Python hash order (R-tool-1) | Checker fixed its own tool; reference loss for one quarter corrected |

Earlier rejections from the first rehearsal:

| Stage | What the Builder handed over | What the Checker found | Outcome |
|---|---|---|---|
| 1 | All shipped checks green | Under 50 concurrent readers the slowest summary read took 4.0 s | Rejected, fixed, re-reviewed, accepted |
| 4 | All shipped checks green | A 180-day soak in a 2 CPU / 3 GiB container grew about 21 MiB of memory per day and was killed around day 145; slowest request 1.004 s | Rejected, fixed in 31 minutes, accepted |

From the second rehearsal (four stages; 7 rejections in the room log, plus one blocking finding raised at a stage's closing run):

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
  (7 sessions, 55 k output tokens). Every later run, including the submitted one, used
  `claude-opus-5-5` on all three seats.
- **Mandates without run rules.** The first mandate set had no "Run rules" block.
  Seats waited on a human, summarised the job when handing off, and stopped
  after one stage; the block at the top of every mandate is the fix for each of these.
- **One subscription for three seats.** In the rehearsal the Builder hit the plan's
  5-hour usage limit in the middle of stage 4 and the room sat idle for about 7 hours.
  Delivery time is read from the room log, so a pause like this counts.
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
  room unusable as a submission. A mandate rule cannot restart a seat that is not
  running, so the submitted run avoided the limit instead: one stage per task message,
  each started in a fresh usage window. No seat stopped at a limit in the submitted run;
  the longest silence in the room was 1 h 33 min, during stage-4 work.

## 7. Known gaps in the setup

- In the rehearsal the seats ran with an empty `CLAUDE_CONFIG_DIR`, an empty memory
  folder and no personal hooks, but their working directory was under the operator's
  home folder, and Claude Code still loaded one instruction file from a parent folder
  (a rule about reply language). It is not part of `mandates/`. For the submitted run
  the seats must be started where no such file is reachable, or that text must be added
  to every mandate.
- `Effort:` is blank in all three mandates because the seats ran at the harness default.
  The files are kept exactly as the seats received them.
- Latency margin at stage 3 is thin. Under the Checker's load probe (50 requests in
  flight, slots=1000, 2 vCPU / 3 GiB container) the slowest stage-3 request took
  0.927 s against the spec's 1 s limit. The Builder measured the planner's choice
  budget (the largest quarter used 33,152 of 60,000) and chose to keep it, reporting the
  reading as within limit with little margin. On a slower judge host a quarter could
  lose its score on time alone. The final readings at stage close, on a quiet machine:
  stage 3, worst plan with 50 in flight 0.746 s and worst read 0.816 s; stage 4, worst
  request with 50 in flight 0.884 s and worst plan 0.804 s. The margin stays under 0.2 s.
- Submitted run (room started 2026-12-19 22:45): the seats' working directory was
  under `/Users/Shared/`, outside the operator's home folder; no `CLAUDE.md` or
  `AGENTS.md` exists in that path or its parents, and the seats used a separate, empty
  `CLAUDE_CONFIG_DIR`. The parent-folder instruction file noted above was therefore not
  reachable in the submitted run.

## 8. Measured cost and time

Submitted run, room ⑪, one stage per task message:

| Measure | Value | Source |
|---|---|---|
| Seats | 3, all `claude-opus-5-5` | `usage.json` |
| Output tokens | 1,037,623 | `usage.json` |
| Input tokens (uncached) | 2,726 | `usage.json` |
| Cache write tokens | 5,600,127 | `usage.json` |
| Cache read tokens | 247,133,499 | `usage.json` |
| Output tokens by seat | Builder 637,038 (61%), Checker 326,145 (31%), Planner 74,440 (7%) | session logs |
| Working time | about 23 h 10 min (stage 1 1 h 40 min, stage 2 4 h 06 min, stage 3 9 h 23 min, stage 4 8 h 01 min) | room log, task message to stage close |
| Wall time, first to last message | about 24 h 10 min (2026-12-19 22:38 to 2026-12-20 22:48, Taiwan time) | room log |
| Verdicts | 1 rejection, 15 acceptances | room log |
| Commits | 48: Builder 33, Checker 14, 1 merge under the machine default name | `git shortlog` |
| Human messages | 4, one task message per stage, nothing in between | room log |
| Messages in the room | 2,895 (81 text, 381 thought, 1,215 tool calls with results) | `room.json` |

Stage closing times (Taiwan time): stage 1 at 00:18, stage 2 at 04:26, stage 3 at 14:43,
stage 4 at 22:44 on 2026-12-20.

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
