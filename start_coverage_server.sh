#!/usr/bin/env bash

set -euo pipefail

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "This launcher requires macOS. On Linux use deploy/systemd/coverage-server.service; see docs/platform_deployment.md." >&2
  exit 2
fi

readonly PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${PROJECT_ROOT}/scripts/start_coverage_server.sh" "$@"
