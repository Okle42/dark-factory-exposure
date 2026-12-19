# Checker tools, stage 1

Run with the challenge repo's venv: `PY=/Users/Shared/DarkFactoryFinal-20261219-2227/starfield-buildathon-2026/.venv/bin/python`.
Start the service first, e.g. `docker build -t s1 ../ && docker run -d --name s1 --cpus 2 --memory 3g -e PORT=8080 -p 127.0.0.1:18080:8080 s1`.

- `quarters.py` — quarter loss vs the §14 starting policy (computed offline inside the tool), per seed plus one max-size quarter, with slowest request and audit result. `$PY quarters.py --url http://127.0.0.1:18080 --seeds 1 2 3 --max-seeds 4 [--oracle]` (`--oracle` also requires each plan to equal §14; `--reference-only` needs no service).
- `test_spec.py` — spec checks for §3–§13 (validation edges, check order, stale_time, idempotency incl. after SIGKILL, export/import, fix_by, changes). `BASE_URL=http://127.0.0.1:18080 CONTAINER=s1 $PY -m pytest -q test_spec.py` (restart checks `docker kill`/`docker start` CONTAINER).
- `load_probe.py` — L3 at L4 size: max fleet (300 deployments × 30 packages, 3,000 releases, 600 advisories), POST /plans slots=1000, GET /exposures limit=500, 50 requests in flight, reset/import ≤ 10 s. `$PY load_probe.py --url http://127.0.0.1:18080`.
