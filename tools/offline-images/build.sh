#!/usr/bin/env bash
# GitHub-hosted runner only. Never invoke Compose, SSH, a registry login or push.
set -euo pipefail
context=$(realpath "${1:?context}")
package=${2:?package}
: "${SOURCE_SHA:?}" "${TOOLING_SHA:?}" "${COMPONENT:?}" "${IMAGE_TAG:?}"
[[ "$SOURCE_SHA" =~ ^[0-9a-f]{40}$ && "$TOOLING_SHA" =~ ^[0-9a-f]{40}$ ]]
case "$COMPONENT" in backend|frontend) ;; *) exit 2;; esac
tools_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$package"
build_args=()
if [[ "$COMPONENT" == frontend ]]; then build_args+=(--build-arg VITE_BASE_PATH=/vr/sales/); fi
docker buildx build --platform linux/amd64 --pull --load --provenance=false --sbom=false \
  --file "$context/Dockerfile" --tag "$IMAGE_TAG" \
  --label "org.opencontainers.image.revision=$SOURCE_SHA" \
  --label "io.sales-journal.build-tooling-revision=$TOOLING_SHA" \
  "${build_args[@]}" "$context"

if [[ "$COMPONENT" == backend ]]; then
  docker run --rm --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
    --cap-drop ALL --security-opt no-new-privileges:true --memory 512m --pids-limit 128 \
    --entrypoint python -i "$IMAGE_TAG" -B - < "$tools_dir/backend-smoke.py"
else
  # Only this newly created CI container is cleaned up; images/volumes are retained.
  container=$(docker run --detach --network none --read-only \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
    --tmpfs /var/cache/nginx:rw,nosuid,nodev,size=16m \
    --tmpfs /var/run:rw,nosuid,nodev,size=4m \
    --security-opt no-new-privileges:true --memory 128m --pids-limit 64 "$IMAGE_TAG")
  trap 'docker rm -f "$container" >/dev/null' EXIT
  ready=false
  for attempt in {1..20}; do
    if docker exec "$container" wget -qO- http://127.0.0.1:8080/health > /dev/null; then ready=true; break; fi
    sleep 1
  done
  [[ "$ready" == true ]]
  docker exec "$container" wget -qO- http://127.0.0.1:8080/vr/sales/ | grep -q '/vr/sales/assets/'
  docker exec "$container" nginx -t
fi

archive="$package/sales-${COMPONENT}-${SOURCE_SHA}-linux-amd64.tar.gz"
# One gzip stream, no expanded .tar on disk; pipefail detects docker save failures.
docker image save "$IMAGE_TAG" | gzip -n -1 > "$archive"
python3 "$tools_dir/release.py" receipt --component "$COMPONENT" --sha "$SOURCE_SHA" \
  --tooling-sha "$TOOLING_SHA" --image "$IMAGE_TAG" --package "$package"
(cd "$package" && sha256sum -c SHA256SUMS)
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  {
    printf '### %s — %s\n\n' "$COMPONENT" "$SOURCE_SHA"
    printf 'Offline smoke passed. No deployment or registry publication.\n\n```json\n'
    cat "$package/receipt.json"
    printf '\n```\n'
  } >> "$GITHUB_STEP_SUMMARY"
fi
