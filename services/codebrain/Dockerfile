# Code Brain (code graph): `codebrain serve` answers contracts/codebrain/v1 on :8080.
# Base: Wolfi (cgr.dev/chainguard/wolfi-base) - glibc, packages patched within days of upstream fixes.
# git talks https only (no openssh-client); rebuild with `docker build --pull --no-cache` to pick up fixes.

FROM cgr.dev/chainguard/wolfi-base AS build
RUN apk add --no-cache python-3.14 py3.14-pip
WORKDIR /src
COPY pyproject.toml ./
COPY codebrain ./codebrain
RUN python3.14 -m venv /venv \
 && /venv/bin/pip install --no-cache-dir --upgrade pip \
 && /venv/bin/pip install --no-cache-dir . \
 && /venv/bin/pip uninstall -y pip

FROM cgr.dev/chainguard/wolfi-base
RUN apk upgrade --no-cache \
 && apk add --no-cache python-3.14 git ca-certificates-bundle \
 && addgroup -g 10001 codebrain && adduser -D -u 10001 -G codebrain -h /home/codebrain codebrain \
 && mkdir -p /data && chown codebrain:codebrain /data
COPY --from=build /venv /venv
ENV PATH=/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CODEBRAIN_DATA_DIR=/data
USER codebrain
EXPOSE 8080
CMD ["codebrain", "serve", "--host", "0.0.0.0", "--port", "8080"]
