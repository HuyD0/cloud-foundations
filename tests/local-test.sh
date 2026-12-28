#!/usr/bin/env bash
# The public CI job never touches Docker Desktop, credentials, GitHub or a real cluster.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export PATH="$tmp:$PATH" KUBECONFIG="$tmp/original" LOG="$tmp/calls"
unset DOCKER_HOST GITHUB_ACTIONS
echo untouched > "$KUBECONFIG"

cat > "$tmp/docker" <<'STUB'
#!/bin/sh
case "$*" in
  'context show') echo "${CONTEXT:-desktop-linux}" ;;
  'context inspect '*) echo unix:///local ;;
  'info '*) echo "Docker Desktop" ;;
  *Config.Labels*) echo "${OWNER_LABEL:-mac}" ;;
  *PortBindings*) echo "6443/tcp=${BIND:-127.0.0.1}:6551" ;;
  *State.Running*) echo true ;;
  *) exit 2 ;;
esac
STUB
cat > "$tmp/k3d" <<'STUB'
#!/bin/sh
echo "k3d $*" >> "$LOG"
test "$*" = "kubeconfig get foundations" && echo temporary
STUB
cat > "$tmp/kubectl" <<'STUB'
#!/bin/sh
test "$(cat "$KUBECONFIG")" = temporary || exit 2
echo "kubectl $*" >> "$LOG"
case "$*" in
  'config current-context') echo k3d-foundations ;;
  'config view '*) echo "https://${SERVER:-127.0.0.1}:6551" ;;
  *'get svc welcome'*) echo "${TYPE:-ClusterIP}" ;;
  *'--raw '*) echo '<title>Local foundations</title>' ;;
  *'wait '*|*'rollout status '*|*'get application '*) ;;
  *) exit 2 ;;
esac
STUB
chmod +x "$tmp/docker" "$tmp/k3d" "$tmp/kubectl"
refuse() {
  if local/cluster.sh "$1" > "$tmp/log" 2>&1; then echo "Unexpected success: $1"; exit 1; fi
  grep -Fq "$2" "$tmp/log" || { cat "$tmp/log"; exit 1; }
}
for command in up follow start stop open dashboard course-prepare course-init course-restore course-build course-up course-check course-backup course-open course-tunnel-prepare course-tunnel-stage course-tunnel-up course-tunnel-check course-beta-prepare course-beta-init course-beta-restore course-beta-check course-beta-backup course-beta-up course-beta-connect course-beta-verify course-beta-tls; do
  GITHUB_ACTIONS=true refuse "$command" 'Actions may only check'
done
DOCKER_HOST=tcp://remote refuse check 'local desktop-linux'
CONTEXT=remote refuse check 'local desktop-linux'
OWNER_LABEL=other refuse stop "Expected this project's node"
BIND=0.0.0.0 refuse check 'Unexpected published ports'
test ! -e "$LOG"
SERVER=other refuse check 'Unexpected context'
if grep -q 'kubectl wait' "$LOG"; then exit 1; fi
TYPE=LoadBalancer refuse check 'must stay internal'
GITHUB_ACTIONS=true local/cluster.sh check
test "$(cat "$KUBECONFIG")" = untouched
echo 'ok   cluster guardrails and read-only health check'
