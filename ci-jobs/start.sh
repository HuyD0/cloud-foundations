#!/usr/bin/env bash
# Run only the job-specific registration. No PAT, Azure identity or Docker daemon.
set -euo pipefail
[[ -n ${CI_JIT:-} && $CI_JIT != disabled && $(id -u) != 0 ]] || exit 1
jit=$CI_JIT
unset CI_JIT
cd /home/runner
exec ./run.sh --jitconfig "$jit"
