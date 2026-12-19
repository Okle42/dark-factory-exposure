# Exposure service — stages 1 to 3

Build and start (from this folder), serving on http://127.0.0.1:8080:

```sh
docker build -t exposure-s3 . && docker run -d --name exposure-s3 -e PORT=8080 -p 8080:8080 exposure-s3
```

No manual setup: state lives in `/data` inside the container and survives
`docker kill` / `docker start` of the same container. Python standard library only; no
network is needed at run time.

Local run without Docker: `DATA_DIR=./data PORT=8080 python3 server.py`.
