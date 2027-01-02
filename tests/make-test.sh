#!/usr/bin/env bash
# Offline test of the Makefile and tools/changed-folders.sh, in a small pretend repo.
# stack.sh and the service's Makefile are stand-ins that only say how they were called.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)" # a few small files; the system empties its temporary folder by itself
unset WHAT TO ID SINCE ALL MAKEFLAGS MFLAGS MAKELEVEL GITHUB_ACTIONS
export GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com

cd "$work"
mkdir -p tools tests docs azure ai-gateway services/ai-gateway
cp "$repo/Makefile" .
mkdir scripts
cp "$repo/scripts/issues.mk" scripts/
cp "$repo/tools/changed-folders.sh" "$repo/tools/mac_job.py" tools/
# shellcheck disable=SC2016 # expanded later, by the stand-ins
{
  printf '#!/usr/bin/env bash\necho "stack $*"\n' >stack.sh
  printf 'check plan deploy rollback logs:\n\t@echo "service $@ $(TO)$(ID)$(SINCE)"\n' >services/ai-gateway/Makefile
  printf '#!/bin/sh\nprintf "%%s\\n" "$SQL"\n' >tools/traces.py
}
chmod +x stack.sh tools/traces.py
touch azure/versions.tf ai-gateway/versions.tf ai-gateway/models.auto.tfvars settings.json README.md docs/a.md
git init -q .
git add .
git commit -qm start

says() { # name, expected output, then the make arguments
  local name="$1" expected="$2" got; shift 2
  got="$(make --no-print-directory "$@" 2>/dev/null)" || got="${got:+$got }refused"
  got="${got% }" # the stand-ins print one when they were given nothing
  if [ "$got" != "$expected" ]; then echo "FAIL $name"; echo "  expected: $expected"; echo "  got:      $got"; exit 1; fi
  echo "ok   $name"
}

says "deploy goes to stack.sh, which asks" "stack up azure" deploy WHAT=azure
says "a slash at the end does not matter" "stack up azure" deploy WHAT=azure/
says "several folders at once" "stack up azure ai-gateway" deploy WHAT="azure ai-gateway"
says "everything only when asked for" "stack up" deploy WHAT=all
says "deploy needs a name" "refused" deploy
says "destroy needs a name" "refused" destroy
says "destroy goes to stack.sh" "stack down azure" destroy WHAT=azure
says "plan needs no name" "stack plan" plan
GITHUB_ACTIONS=true says "on GitHub it does not ask" "stack deploy azure" deploy WHAT=azure
says "a service goes to its own Makefile" "service deploy" deploy WHAT=services/ai-gateway
says "the gateway and its service are not mixed up" "stack up ai-gateway" deploy WHAT=ai-gateway
says "rollback passes the build on" "service rollback abc1234" rollback WHAT=services/ai-gateway TO=abc1234
says "infrastructure has no rollback" "refused" rollback WHAT=azure
says "a service is not destroyed" "refused" destroy WHAT=services/ai-gateway
says "a service is named on its own" "refused" deploy WHAT="azure services/ai-gateway"
says "check on one service" "service check" check WHAT=services/ai-gateway
says "an unknown folder is refused" "refused" check WHAT=nope
says "logs of the only service" "service logs gw_1" logs ID=gw_1
says "logs of a named service" "service logs 7d" logs WHAT=services/ai-gateway SINCE=7d
says "with two services, logs needs a name" "refused" logs SERVICES="services/ai-gateway services/second"
says "settings" "stack settings save" settings-save
# shellcheck disable=SC2016 # nothing here may be expanded: that is the test
question='select $.a.b, "q" from calls -- $HOME `date` $(shell date)'
says "a question arrives exactly as typed" "$question" query SQL="$question"
SQL="$question" says "also from the environment" "$question" query

picks() { # name, expected list, then the files to change
  local name="$1" expected="$2" file got; shift 2
  git checkout -q --detach master 2>/dev/null || git checkout -q --detach main
  for file in "$@"; do mkdir -p "$(dirname "$file")"; echo "# changed" >>"$file"; done
  git add .
  git commit -qm "$name"
  got="$(tools/changed-folders.sh HEAD^ "${event:-pull_request}")"
  if [ "$got" != "$expected" ]; then echo "FAIL $name"; echo "  expected: $expected"; echo "  got:      $got"; exit 1; fi
  echo "ok   $name"
}

every='["ai-gateway","azure","services/ai-gateway"]'
picks "one folder" '["azure"]' azure/main.tf
picks "the gateway without its service" '["ai-gateway"]' ai-gateway/main.tf
picks "the service without the gateway" '["services/ai-gateway"]' services/ai-gateway/service/app.py
picks "the chosen models matter to both" '["ai-gateway","services/ai-gateway"]' ai-gateway/models.auto.tfvars
picks "docs need no folder" '[]' README.md docs/a.md
picks "course and runner checks run in scripts" '[]' local/course/application.yaml runners/runner.py
picks "alpha checks run in scripts" '[]' tests/alpha-test.py tools/alpha.py
picks "local gateway keeps the service tests" '["services/ai-gateway"]' local/gateway/delivery.py
picks "mixed paths are a union" '["azure","services/ai-gateway"]' local/gateway/runtime.py azure/main.tf
picks "newline stays inside a single service path" '["services/ai-gateway"]' $'local/gateway/one\nazure/fake.py'
picks "runner changes stay in scripts" '[]' runners/new.py
picks "shared settings matter to all" "$every" settings.json
picks "shared backend matters to all" "$every" backend.json
picks "CI files do not expand the selection" '["azure"]' .github/workflows/checks.yml azure/main.tf
picks "CI-only review" '[]' tests/make-test.sh tools/changed-folders.sh .github/workflows/checks.yml
picks "unrelated new tools" '[]' somewhere/new.txt
picks "unrecognized Terraform" "$every" somewhere/new.tf
picks "nested documentation" '[]' azure/README.md
event=push picks "main keeps the gateway gate" '["services/ai-gateway"]' docs/guide.md tests/make-test.sh
event=push picks "main gateway code" '["services/ai-gateway"]' services/ai-gateway/service/app.py
event=push picks "main expands stack changes" "$every" azure/main.tf README.md
event=push picks "main expands shared inputs" "$every" stack.sh
if [ "$(tools/changed-folders.sh HEAD)" != '[]' ]; then echo "FAIL empty comparison"; exit 1; fi
if [ "$(tools/changed-folders.sh)" != "$every" ]; then echo "FAIL no base means every folder"; exit 1; fi
if tools/changed-folders.sh no-such-commit >/dev/null 2>&1; then echo "FAIL an unknown base was accepted"; exit 1; fi
echo "ok   no base means every folder, and an unknown one is an error"

# A cloud machine gets its tools from tools/cloud-setup.sh. The versions must be the ones GitHub and the Mac use.
setup="$repo/tools/cloud-setup.sh"
pinned() { sed -n "s/^$1=//p" "$setup"; }
grep -qF "terraform_version: \"$(pinned TERRAFORM)\"" "$repo/.github/workflows/checks.yml" || { echo "FAIL cloud setup has another Terraform than GitHub"; exit 1; }
grep -qF "koalaman/shellcheck:v$(pinned SHELLCHECK)@" Makefile || { echo "FAIL cloud setup has another shellcheck than the Makefile"; exit 1; }
grep -qF "version: $(pinned SHELLCHECK)'" Makefile || { echo "FAIL the Makefile looks for another shellcheck"; exit 1; }
grep -qF "uv==$(pinned UV))" Makefile || { echo "FAIL cloud setup has another uv than the Makefile"; exit 1; }
echo "ok   cloud tools have the versions used everywhere else"
if [ -n "$(env -u CLAUDE_CODE_REMOTE bash "$setup" --hook 2>&1)" ]; then echo "FAIL the session hook did something outside the cloud"; exit 1; fi
echo "ok   the session hook does nothing outside the cloud"

stubs="$work/stubs"; mkdir "$stubs"
stub() { printf '#!/bin/sh\necho "%s"\n' "$2" >"$stubs/$1"; chmod +x "$stubs/$1"; }
plain() { PATH="$stubs:$PATH" make -n --no-print-directory "$@" 2>/dev/null; }
mkdir -p tests; touch tests/one.sh
stub shellcheck "version: $(pinned SHELLCHECK)"
case "$(plain check/scripts)" in shellcheck\ *) ;; *) echo "FAIL the pinned shellcheck was not used"; exit 1 ;; esac
stub shellcheck "version: 0.9.0"
case "$(plain check/scripts)" in docker\ run\ *) ;; *) echo "FAIL another shellcheck version was used"; exit 1 ;; esac
echo "ok   only the pinned shellcheck replaces Docker"

# Where /tmp looks like a repository, checks get a temporary folder elsewhere. A folder someone chose is kept.
# shellcheck disable=SC2016 # expanded later, by make or the stand-in
printf 'show-tmp:\n\t@echo "$${TMPDIR:-unset}"\n' >show.mk
tmp() { # what the Makefile found at /tmp/.git, then an optional TMPDIR
  local mark="$1"; shift
  env -u TMPDIR HOME="$work/home" "$@" make --no-print-directory -f Makefile -f show.mk show-tmp TMP_REPO="$mark"
}
moved="$work/home/.cache/check-tmp"
if [ "$(tmp /tmp/.git)" != "$moved" ] || [ ! -d "$moved" ]; then echo "FAIL checks would use a /tmp that looks like a repository"; exit 1; fi
if [ "$(tmp /tmp/.git TMPDIR="$work/docs")" != "$work/docs" ]; then echo "FAIL a chosen temporary folder was replaced"; exit 1; fi
if [ "$(tmp "")" != unset ]; then echo "FAIL the temporary folder moved on an ordinary machine"; exit 1; fi
echo "ok   checks avoid a /tmp that looks like a repository"

# The setup script with stand-ins for every tool and no network, so nothing is downloaded or installed.
stub terraform "Terraform v$(pinned TERRAFORM)"
stub shellcheck "version: $(pinned SHELLCHECK)"
stub uv "uv $(pinned UV) --managed-python"
stub python3.12 "Python 3.12.3"
# shellcheck disable=SC2016 # expanded later, by make or the stand-in
printf '#!/bin/sh\nif [ "$1" = -m ]; then echo x86_64; else echo Linux; fi\n' >"$stubs/uname"
printf '#!/bin/sh\nexit 6\n' >"$stubs/curl"
chmod +x "$stubs/uname" "$stubs/curl"
run_setup() { env -u CLAUDE_ENV_FILE HOME="$work/home" CLAUDE_CODE_REMOTE=true PATH="$stubs:$PATH" bash "$setup" "$@" 2>/dev/null; }
if ! got="$(run_setup)"; then echo "FAIL a complete machine was refused"; exit 1; fi
case "$got" in "Cloud machine ready: "*BLOCKED*) ;; *) echo "FAIL a complete machine was not ready"; exit 1 ;; esac
stub terraform "Terraform v1.0.0"
stub shellcheck "version: 0.9.0"
if got="$(run_setup)"; then echo "FAIL setup hid a failed download"; exit 1; fi
case "$got" in "Cloud machine NOT ready: Terraform shellcheck."*) ;; *) echo "FAIL setup did not name every missing tool"; exit 1 ;; esac
if ! got="$(run_setup --hook)"; then echo "FAIL the hook failed, so the session is not shown why"; exit 1; fi
case "$got" in "Cloud machine NOT ready: "*) ;; *) echo "FAIL the session was not told what is missing"; exit 1 ;; esac
echo "ok   setup says ready only when every tool is right, and one failure does not stop the others"

# A download that arrives but is not the chosen file must never be unpacked or installed.
stub terraform "Terraform v$(pinned TERRAFORM)"
# shellcheck disable=SC2016 # expanded later, by the stand-in
printf '#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ "$1" = -o ]; then echo wrong >"$2"; fi; shift; done\n' >"$stubs/curl"
for tool in tar install; do printf '#!/bin/sh\necho %s >>"%s"\n' "$tool" "$work/used" >"$stubs/$tool"; chmod +x "$stubs/$tool"; done
if run_setup >/dev/null; then echo "FAIL setup accepted a wrong file"; exit 1; fi
if [ -e "$work/used" ]; then echo "FAIL a file with a wrong checksum was used"; exit 1; fi
echo "ok   a download with a wrong checksum is never used"
