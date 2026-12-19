# Exposure service — stages 1 and 2

Build and start (from this folder), serving on http://127.0.0.1:8080:

```sh
docker build -t exposure-s2 . && docker run -d --name exposure-s2 -e PORT=8080 -p 8080:8080 exposure-s2
```

No manual setup: state lives in `/data` inside the container and survives
`docker kill` / `docker start` of the same container. Python standard library only; no
network is needed at run time.

Local run without Docker: `DATA_DIR=./data PORT=8080 python3 server.py`.
