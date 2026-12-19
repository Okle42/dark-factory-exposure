# Checker tools, stage 2

`PY=/Users/Shared/DarkFactoryFinal-20261219-2227/starfield-buildathon-2026/.venv/bin/python`; start the service with
`docker run -d --name s2 --cpus 2 --memory 3g -e PORT=8080 -p 127.0.0.1:18280:8080 <image>`.

- `quarters.py` — world_2 quarter loss vs the stage-2 starting policy (computed offline in the tool and itself held to world_2's plan rules), slowest request, audit; prints stage 1's held-back gain (50.72%) beside it. `$PY quarters.py --url http://127.0.0.1:18280 --seeds 1 2 3 --max-seeds 4 [--oracle]` (`--oracle`: every plan must equal the policy).
- `test_spec2.py` — ecosystems, the four version grammars and orders, same-version-written-two-ways, as-written echo, shared slots and rule 4 in slots, yanks, freezes, export/import and SIGKILL of the new state. `BASE_URL=http://127.0.0.1:18280 CONTAINER=s2 $PY -m pytest -q test_spec2.py` (`POLICY=1` for exact policy targets). Also run `../../stage-1/checks/test_spec.py` against the stage-2 service.
- `import_check.py` — a real stage-1 service's export (play N days of a world_1 quarter) imported into stage 2: every recorded response replays exactly, packages are `plain`, the quarter continues and audits, foreign documents are 422 and change nothing. `$PY import_check.py --s1 http://127.0.0.1:<stage-1 port> --s2 http://127.0.0.1:18280`.
- `dashboard_check.py` — the dashboard in Chromium at 375 px and 1440 px in every state (before open, error for feed/team/unknown token, loaded, each filter incl. an empty one, refresh); values vs GET /summary and GET /exposures, no foreign requests, no sideways scroll; screenshots to `--shots`. `$PY dashboard_check.py --url http://127.0.0.1:18280 --shots ./shots`.
- `load_probe.py` — L3 at L4 size across the 4 ecosystems: max fleet, POST /plans slots=1000 with shared slots, GET /exposures limit=500 (with and without ecosystem), 50 requests in flight, reset/import ≤ 10 s. `$PY load_probe.py --url http://127.0.0.1:18280`.
