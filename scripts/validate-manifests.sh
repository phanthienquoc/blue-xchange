#!/usr/bin/env bash
# Renders infra/k3s and rejects changes that could run two workers on one
# Telegram session or drop its persisted state.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
rendered="$(kubectl kustomize infra/k3s)"

require() {
  grep -Eq -- "$1" <<< "$rendered" || { echo "::error::$2" >&2; exit 1; }
}
require '^  replicas: [01]$' "blue-worker must run 0 or 1 replica."
require '^    type: Recreate$' "blue-worker must use the Recreate strategy."
require '^      terminationGracePeriodSeconds: 60$' "The grace period must cover the 45s order drain."
require '^        - app\.session_guard$' "The session guard initContainer is required."
require '^          claimName: blue-data$' "The worker must mount the persistent session volume."
if grep -Eq '^kind: (Secret|HorizontalPodAutoscaler)$' <<< "$rendered"; then
  echo "::error::Secrets and autoscalers must not be declared here." >&2
  exit 1
fi
echo "Production manifest contract passed."
