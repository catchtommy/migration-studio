# Migration Studio UI: the Vite build served by nginx, which also proxies /api to the backend.
# Base: Wolfi (cgr.dev/chainguard/wolfi-base) - packages patched within days of upstream fixes; replaces the Alpine
# nginx image. Runs as a non-root user on :8080. STUDIO_API_UPSTREAM: the backend (default http://backend:8000).
# Rebuild with `docker build --pull --no-cache` to pick up fixes.

FROM cgr.dev/chainguard/wolfi-base AS build
RUN apk add --no-cache nodejs-24 npm
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM cgr.dev/chainguard/wolfi-base
RUN apk upgrade --no-cache \
 && apk add --no-cache nginx-mainline \
 && addgroup -g 10001 web && adduser -D -u 10001 -G web -h /home/web web \
 && mkdir -p /tmp/nginx && chown web:web /tmp/nginx
COPY docker/nginx.conf /etc/nginx/nginx.conf
COPY docker/studio.conf.template /etc/nginx/studio.conf.template
COPY --chmod=0755 docker/entrypoint.sh /entrypoint.sh
COPY --from=build /src/dist /usr/share/studio
ENV STUDIO_API_UPSTREAM=http://backend:8000
USER web
EXPOSE 8080
ENTRYPOINT ["/entrypoint.sh"]
