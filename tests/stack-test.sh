#!/usr/bin/env bash
# Offline test of stack.sh: terraform and az are replaced by stand-ins that
# only write down how they were called.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

mkdir -p "$work/bin" "$work/repo"
cp "$repo/stack.sh" "$repo/settings.json" "$repo/backend.json" "$work/repo/"
for folder in bootstrap azure foundry databricks databricks-gateway ai-gateway-foundation ai-gateway gcp; do mkdir -p "$work/repo/$folder"; done
export LOG="$work/log" ACCOUNT_EXISTS="" EMPTY="" FAIL_ON="" SIGNED_OUT="" NO_GITHUB="" SAVED="" ACTION=create
SUBSCRIPTION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["subscription_id"])' "$repo/settings.json")"
export SUBSCRIPTION

cat >"$work/bin/az" <<'S'
#!/usr/bin/env bash
case "$*" in
  "account show"*) echo "$SUBSCRIPTION" ;;
  "storage account list"*) [ -z "$SIGNED_OUT" ] || exit 1; echo "$ACCOUNT_EXISTS" ;;
  "storage blob list"*) [ -z "$SIGNED_OUT" ] || exit 1; printf '%s\n' $SAVED ;;
  "storage blob "*)
    action="$3" name="" file=""
    while [ $# -gt 0 ]; do case "$1" in --name) name="$2" ;; --file) file="$2" ;; esac; shift; done
    echo "$action $name" >>"$LOG"
    if [ "$action" = download ]; then echo "from Azure" >"$file"; fi ;;
esac
S
# shellcheck disable=SC2016 # expanded later, by the stand-in
printf '#!/usr/bin/env bash\n[ -z "$NO_GITHUB" ]\n' >"$work/bin/gh"
cat >"$work/bin/terraform" <<'S'
#!/usr/bin/env bash
folder="${1#-chdir=}"; shift
case "$1" in
  init)    case "$*" in *-reconfigure*-backend-config*) case "$*" in *-lockfile=readonly*) ;; *) echo "unlocked $folder" >>"$LOG" ;; esac ;; esac
           case "$*" in *-migrate-state*) echo "migrate $folder" >>"$LOG" ;; esac ;;
  state)   case " $EMPTY " in *" $folder "*) exit ;; esac; grep -qx "destroy $folder" "$LOG" || printf 'data.x.y\nx.y\n' ;;
  show)    echo "{\"resource_changes\":[{\"address\":\"x.y\",\"change\":{\"actions\":[\"$ACTION\"]}}]}" ;;
  *)       echo "$1 $folder" >>"$LOG"
           [ "$folder" != "$FAIL_ON" ] || exit 1
           if [ "$1" = apply ]; then printf 'x.y: Creation complete [id=private-id]\n\nOutputs:\nhost = private-host\n'; fi
           if [ "$folder" = bootstrap ] && [ -f bootstrap/backend_override.tf ]; then echo '{}' >bootstrap/terraform.tfstate; fi ;;
esac
S
chmod +x "$work/bin/"*
PATH="$work/bin:$PATH"

check() { # name, expected log, then the stack.sh arguments
  local name="$1" expected="$2"; shift 2
  : >"$LOG"
  "$work/repo/stack.sh" "$@" >"$work/out" 2>&1 || echo "exit" >>"$LOG"
  if [ "$(paste -sd, "$LOG")" != "$expected" ]; then
    echo "FAIL $name"; echo "  expected: $expected"; echo "  got:      $(paste -sd, "$LOG")"; cat "$work/out"; exit 1
  fi
  echo "ok   $name"
}

check "up runs in order and skips what has no settings" \
  "apply azure,apply foundry,apply databricks,apply databricks-gateway" up
touch "$work/repo/ai-gateway-foundation/terraform.tfvars" "$work/repo/ai-gateway/terraform.tfvars" "$work/repo/gcp/terraform.tfvars"
check "up includes the optional folders once they have settings" \
  "apply azure,apply foundry,apply databricks,apply databricks-gateway,apply ai-gateway-foundation,apply gcp,apply ai-gateway" up
check "down is the reverse and leaves bootstrap and the gateway's identity" \
  "destroy ai-gateway,destroy gcp,destroy databricks-gateway,destroy databricks,destroy foundry,destroy azure" down
check "the gateway's identity is not removed while the gateway exists" "exit" down ai-gateway-foundation
EMPTY=ai-gateway check "the gateway's identity is not removed while gcp trusts it" "exit" down ai-gateway-foundation
EMPTY="ai-gateway gcp" check "the gateway's identity is removed only by name" "destroy ai-gateway-foundation" down ai-gateway-foundation
check "named folders keep the build order" "apply azure,apply databricks" up databricks azure
check "an unknown folder is refused" "exit" down bootstrap
check "a folder others are built on is not destroyed first" "exit" down databricks
EMPTY=gcp check "an empty folder is skipped" \
  "destroy ai-gateway,destroy databricks-gateway,destroy databricks,destroy foundry,destroy azure" down
FAIL_ON=databricks check "a failure stops the build" "apply azure,apply foundry,apply databricks,exit" up
FAIL_ON=databricks check "a failure stops the teardown before azure" \
  "destroy ai-gateway,destroy gcp,destroy databricks-gateway,destroy databricks,exit" down
EMPTY=gcp check "the gateway does not wait for gcp while it uses no Google model" "plan ai-gateway" plan ai-gateway
echo '  # x = "google/y"' >"$work/repo/ai-gateway/models.auto.tfvars"
check "a comment about a Google model does not count" "destroy gcp" down gcp
echo '  x = "google/y"' >"$work/repo/ai-gateway/models.auto.tfvars"
check "gcp is not destroyed while the gateway uses a Google model" "exit" down gcp
EMPTY=gcp check "the gateway cannot be planned before the Google project it uses" "" plan ai-gateway
rm "$work/repo/ai-gateway/models.auto.tfvars"
rm "$work/repo/ai-gateway-foundation/terraform.tfvars" "$work/repo/ai-gateway/terraform.tfvars" "$work/repo/gcp/terraform.tfvars"
check "down does not skip gcp resources silently" "exit" down gcp
SUBSCRIPTION=other check "the wrong subscription is refused" "exit" up
SIGNED_OUT=yes check "an expired sign-in is not taken for a first run" "exit" bootstrap
[ ! -f "$work/repo/bootstrap/backend_override.tf" ] || { echo "FAIL a local state was started while signed out"; exit 1; }
NO_GITHUB=yes check "bootstrap needs a GitHub sign-in" "exit" bootstrap
FAIL_ON=bootstrap check "a failed first run can be repeated" "apply bootstrap,exit" bootstrap
check "bootstrap starts locally, then moves its state" "apply bootstrap,migrate bootstrap" bootstrap
ACCOUNT_EXISTS=yes check "later bootstrap runs use the stored state" "apply bootstrap" bootstrap
check "plan changes nothing" "plan azure,plan foundry,plan databricks,plan databricks-gateway" plan
EMPTY=azure check "plan skips what cannot be planned yet" "plan azure,plan foundry" plan
SUBSCRIPTION="" ARM_USE_OIDC=true check "deploy plans, then applies, without asking" "plan azure,apply azure,plan foundry,apply foundry" deploy azure foundry
if grep -q private "$work/out"; then echo "FAIL deploy printed IDs or outputs"; exit 1; fi
FAIL_ON=azure check "deploy stops at a failure" "plan azure,exit" deploy
ACTION=delete check "deploy refuses to delete" "plan azure,exit" deploy azure
ACTION=delete ALLOW_DELETE=yes check "deploy deletes when allowed" "plan azure,apply azure" deploy azure

echo "mine" >"$work/repo/gcp/terraform.tfvars"
check "settings save copies the files that exist" "upload gcp/terraform.tfvars" settings save
SAVED="gcp/terraform.tfvars ai-gateway/terraform.tfvars" check "settings restore gets only what is missing" "download ai-gateway/terraform.tfvars" settings restore
if [ "$(cat "$work/repo/gcp/terraform.tfvars" "$work/repo/ai-gateway/terraform.tfvars" | paste -sd, -)" != "mine,from Azure" ]; then echo "FAIL restore replaced a local file"; exit 1; fi
SIGNED_OUT=yes check "settings stops when the storage cannot be opened" "exit" settings restore
check "settings needs to know which way" "exit" settings
