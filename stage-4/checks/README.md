# Checker tools, stage 4

`PY=/Users/Shared/DarkFactoryFinal-20261219-2227/starfield-buildathon-2026/.venv/bin/python`; start the service with
`docker run -d --name s4 --cpus 2 --memory 3g -e PORT=8080 -p 127.0.0.1:18480:8080 <image>`.

- `quarters.py` — measures world_4 quarter loss with the full world_4 audit: records, summary, reads of the past, and as_of+known reads. It compares against the stage-4 starting policy, which the tool computes offline: stage 3's policy under T1–T5, leaving off exposures accepted on the plan's day. The policy is itself held to world_4's plan rules. It reports the gain beside stage 3's held-back 74.74%. Quarters are given as SEED:PROFILE, with profile one of standard, shared, staggered or interrupted. Run `$PY quarters.py --url http://127.0.0.1:18480 --quarters 1 2:shared 3:interrupted --max 4 [--oracle]`. `--oracle` requires every plan to equal the policy's, and `--reference-only` gives the policy's losses alone.
- `test_spec4.py` — `-k wi12` covers amendments and withdrawals (record, validation, 409 withdrawn, idempotency, coverage now and as_of), fix_by from the severity of the day read, `since`, and acceptances (shape, 404/409, accepted_until, not overdue, weight 0). It also covers plans leaving accepted exposures off (POLICY=1) and survival across export/import and SIGKILL. `-k wi13` covers the 14-day late-scan window, a late scan lasting only until the next scan, opened_day as the first moment, same-day order, `known` reads and their 422s, a failed upgrade, and history across export/import and SIGKILL. Run `BASE_URL=http://127.0.0.1:18480 CONTAINER=s4 $PY -m pytest -q test_spec4.py`. Also run the stage-1, stage-2 and stage-3 suites against the stage-4 service.
- `import_check.py` — imports a real stage-3 service's export (30 days of a world_3 shared quarter) into stage 4. It checks:
  - every recorded response replays exactly;
  - nothing is amended, withdrawn or accepted;
  - as_of reads equal stage 3's;
  - a scan dated before the document's highest day gets 409 stale_time;
  - `known` below that day gets 422, and at it gets 200;
  - the quarter then continues and is audited;
  - a foreign document gets 422.

  Run `$PY import_check.py --s3 http://127.0.0.1:<stage-3 port> --s4 http://127.0.0.1:18480`.
- `load_probe.py` — `--part sets` is unchanged from stage 3: lockstep clusters, the deep chain, rule-4 cross-checks, and 50 in flight with a plan. `--part past` runs 180 days with stage-4 traffic: late scans 1–14 days back, amendments, withdrawals, acceptances and `since` flags. It then times as_of and as_of+known reads (paged and /summary) and 50 in flight, and checks that export and a re-import of that export leave current, as_of and as_of+known reads and 402 replays identical. It also records peak memory. Every request must take at most 1 s, and export and import at most 10 s. Run `$PY load_probe.py --url http://127.0.0.1:18480 --part sets --k 2 4 6 8 10 --chain` and `... --part past --container s4`.
