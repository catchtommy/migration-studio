#!/usr/bin/env bash
# Builds the backend, Code Brain and UI images from fresh bases and fails if Trivy finds any vulnerability
# (all severities, fixed or not), so a new CVE stops the pipeline instead of reaching production.
#   ci/scan-images.sh [tag]        # needs Docker; TRIVY_IMAGE overrides the scanner image
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="${1:-local}"
TRIVY_IMAGE="${TRIVY_IMAGE:-aquasec/trivy:0.77.0}"

docker build --pull --no-cache -t "studio-backend:$TAG" "$ROOT/backend"
docker build --pull --no-cache -t "codebrain:$TAG" "$ROOT/services/codebrain"
docker build --pull --no-cache -t "studio-frontend:$TAG" "$ROOT/frontend"

status=0
for img in "studio-backend:$TAG" "codebrain:$TAG" "studio-frontend:$TAG"; do
  echo "== $img"
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock "$TRIVY_IMAGE" image \
    --scanners vuln --severity UNKNOWN,LOW,MEDIUM,HIGH,CRITICAL --exit-code 1 "$img" || status=1
done
exit $status
