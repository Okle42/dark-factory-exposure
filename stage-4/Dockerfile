# Standard library only: nothing is fetched at run time (spec §2).
FROM python:3.12-slim
WORKDIR /app
COPY server.py service.py store.py planner.py rules.py dashboard.py ./
RUN mkdir -p /data
ENV PORT=8080 DATA_DIR=/data PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080
CMD ["python", "-u", "server.py"]
