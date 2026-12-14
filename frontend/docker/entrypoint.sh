#!/bin/sh
# Writes the site config with the backend's address (STUDIO_API_UPSTREAM), then runs nginx in the foreground.
set -eu
case "$STUDIO_API_UPSTREAM" in
  http://*|https://*) ;;
  *) echo "STUDIO_API_UPSTREAM must be an http(s) URL, got: $STUDIO_API_UPSTREAM" >&2; exit 1 ;;
esac
sed "s|__STUDIO_API_UPSTREAM__|${STUDIO_API_UPSTREAM%/}|g" /etc/nginx/studio.conf.template > /tmp/nginx/studio.conf
exec nginx -e /dev/stderr -g 'daemon off;'
