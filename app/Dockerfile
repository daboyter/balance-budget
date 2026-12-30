# Dockerfile: for running Balance on an always-on server instead of your own
# computer. docs/server.md has the steps and the warnings; for one computer,
# use start.py and ignore this.

# Small official Python image (Debian-based, no extras).
FROM python:3.13-slim

WORKDIR /app

# Install packages first, in their own step: Docker caches each step, so a
# code-only change skips the slow pip install on the next build.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Then the app code itself.
COPY . .

# BALANCE_DB: the database file; map a folder on the host to /data. The secret
#             key, your family.toml and the backups live beside it.
# BALANCE_BEHIND_PROXY: something in front handles HTTPS (docs/server.md).
# PYTHONUNBUFFERED: show print() output in `docker logs` immediately.
ENV BALANCE_DB=/data/balance.db \
    BALANCE_BEHIND_PROXY=1 \
    PYTHONUNBUFFERED=1

EXPOSE 8150

# gunicorn is a production web server. One worker process with 4 threads is
# plenty for a household.
CMD ["gunicorn", "--bind", "0.0.0.0:8150", "--workers", "1", "--threads", "4", \
     "--access-logfile", "-", "app:app"]
