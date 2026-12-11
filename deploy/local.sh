#!/usr/bin/env sh
# Build and run the production image locally (needs Docker). From the repo root:
#   sh deploy/local.sh build        build the image, tagged nykaa-agent:local
#   sh deploy/local.sh run          run it on http://127.0.0.1:8000 (Ctrl+C stops it)
#   sh deploy/local.sh run-limited  run it with Render's free limits (512 MB, 0.1 CPU)
#   sh deploy/local.sh smoke        check /health, /ready, /version and one /ask
#
# Same image as staging and production; only environment variables differ.
# APP_ENV=dev here; never pass real secrets on the command line (use --env-file).
set -eu

IMAGE=nykaa-agent:local
PORT=${PORT:-8000}

case "${1:-}" in
  build)
    docker build -f deploy/Dockerfile -t "$IMAGE" \
      --build-arg GIT_SHA="$(git rev-parse HEAD)" \
      --build-arg BUILD_TIME="$(date -u +%Y-%m-%dT%H:%M:%SZ)" .
    docker image inspect -f 'size: {{.Size}} bytes' "$IMAGE"
    ;;
  run)
    docker run --rm -p "$PORT:8000" -e APP_ENV=dev --name nykaa-agent "$IMAGE"
    ;;
  run-limited)
    docker run --rm -p "$PORT:8000" -e APP_ENV=dev --memory=512m --memory-swap=512m --cpus=0.1 \
      --name nykaa-agent "$IMAGE"
    ;;
  smoke)
    base="http://127.0.0.1:$PORT"
    for path in /health /ready /version; do
      printf '%s: ' "$path"; curl -fsS "$base$path"; echo
    done
    curl -fsS -X POST "$base/ask" -H 'Content-Type: application/json' \
      -d '{"query": "Where is my order NYK-1009?", "session_id": "smoke"}'; echo
    ;;
  *)
    sed -n '2,9p' "$0"; exit 2
    ;;
esac
