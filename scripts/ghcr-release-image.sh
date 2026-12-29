#!/usr/bin/env bash
# state  <image:tag>  -> prints "absent" or "present"; fails on any other registry error
# digest <image:tag>  -> prints the registry digest after verifying linux/arm64
set -euo pipefail

mode="${1:-}"
image="${2:-}"
[[ "$image" =~ ^ghcr\.io/[a-z0-9._/-]+:prod-v[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{40}$ ]] || {
  echo "Usage: $0 state|digest ghcr.io/<owner>/<image>:prod-vX.Y.Z-<full-sha>" >&2
  exit 2
}

case "$mode" in
  state)
    if output="$(docker buildx imagetools inspect "$image" 2>&1)"; then
      echo present
    elif grep -Fqx "ERROR: $image: not found" <<< "$output" ||
      grep -Eiq 'manifest unknown|name_unknown|no such manifest|manifest not found' <<< "$output"; then
      echo absent
    else
      # Auth and network failures are not permission to publish.
      echo "::error::Unable to determine the state of $image" >&2
      printf '%s\n' "$output" >&2
      exit 1
    fi
    ;;
  digest)
    digest="$(docker buildx imagetools inspect "$image" | awk '$1 == "Digest:" {print $2; exit}')"
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "::error::No registry digest for $image" >&2; exit 1; }
    # Inspect exactly what the cluster will pull, not the local build.
    docker pull --platform linux/arm64 "${image%:*}@$digest" >&2
    platform="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "${image%:*}@$digest")"
    [[ "$platform" == "linux/arm64" ]] || { echo "::error::$image is $platform, expected linux/arm64" >&2; exit 1; }
    echo "$digest"
    ;;
  *)
    echo "Unknown mode: $mode" >&2
    exit 2
    ;;
esac
