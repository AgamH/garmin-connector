FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# Runs as root: Fly mounts the /data volume owned by root.
RUN pip install . && mkdir -p /data

ENV HOST=0.0.0.0 PORT=8080 GARMINTOKENS=/data/garmin
EXPOSE 8080
CMD ["garmin-connector", "--http"]
