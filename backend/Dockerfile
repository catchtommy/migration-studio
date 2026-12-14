# Migration Studio backend (API; the same image runs agent workers: `python -m app.worker`).
# Base: Wolfi (cgr.dev/chainguard/wolfi-base) - glibc, packages patched within days of upstream fixes.
# git talks https only (no openssh-client); rebuild with `docker build --pull --no-cache` to pick up fixes.

FROM cgr.dev/chainguard/wolfi-base AS build
RUN apk add --no-cache python-3.14 py3.14-pip
WORKDIR /src
COPY pyproject.toml ./
COPY app ./app
RUN python3.14 -m venv /venv \
 && /venv/bin/pip install --no-cache-dir --upgrade pip \
 && /venv/bin/pip install --no-cache-dir . \
 && /venv/bin/pip uninstall -y pip

FROM cgr.dev/chainguard/wolfi-base
RUN apk upgrade --no-cache \
 && apk add --no-cache python-3.14 git ca-certificates-bundle bash patch \
 && git config --system user.name "Migration Studio" \
 && git config --system user.email "studio@localhost" \
 && addgroup -g 10001 studio && adduser -D -u 10001 -G studio -h /home/studio studio \
 && mkdir -p /data && chown studio:studio /data
COPY --from=build /venv /venv
WORKDIR /app
COPY --chown=studio:studio app ./app
ENV PATH=/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STUDIO_DATA_DIR=/data
USER studio
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
