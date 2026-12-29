#!/usr/bin/env bash
set -euo pipefail

helper="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/ghcr-release-image.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

cat > "$tmp/docker" <<'MOCK'
#!/usr/bin/env bash
case "$1 $2" in
  "buildx imagetools")
    case "$MOCK" in
      absent) echo "ERROR: $4: not found" >&2; exit 1 ;;
      denied) echo "ERROR: 403 Forbidden" >&2; exit 1 ;;
      *) echo "Digest:    sha256:$(printf 'a%.0s' {1..64})" ;;
    esac ;;
  "pull --platform") echo pulled ;;
  "image inspect") [[ "$MOCK" == amd64 ]] && echo linux/amd64 || echo linux/arm64 ;;
  *) exit 90 ;;
esac
MOCK
chmod +x "$tmp/docker"
export PATH="$tmp:$PATH"
image="ghcr.io/phanthienquoc/blue-xchange/worker:prod-v1.2.3-0123456789abcdef0123456789abcdef01234567"

[[ "$(MOCK=ok bash "$helper" state "$image")" == present ]]
[[ "$(MOCK=absent bash "$helper" state "$image")" == absent ]]
[[ "$(MOCK=ok bash "$helper" digest "$image")" == "sha256:$(printf 'a%.0s' {1..64})" ]]

expect_failure() {
  if "$@" >/dev/null 2>&1; then echo "Expected failure: $*" >&2; exit 1; fi
}
expect_failure env MOCK=denied bash "$helper" state "$image"
expect_failure env MOCK=absent bash "$helper" digest "$image"
expect_failure env MOCK=amd64 bash "$helper" digest "$image"
expect_failure env MOCK=ok bash "$helper" state "${image%:*}:latest"
echo "GHCR release helper tests passed."
