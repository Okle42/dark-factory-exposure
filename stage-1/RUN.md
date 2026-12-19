# Exposure service — stage 1

Build and start (from this folder), serving on http://127.0.0.1:8080:

```sh
docker build -t exposure-s1 . && docker run -d --name exposure-s1 -e PORT=8080 -p 8080:8080 exposure-s1
```

No manual setup: state lives in `/data` inside the container and survives
`docker kill` / `docker start` of the same container. Python standard library only; no
network is needed at run time.

Local run without Docker: `DATA_DIR=./data PORT=8080 python3 server.py`.
