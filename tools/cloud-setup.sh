#!/usr/bin/env bash
# Gets a fresh Linux cloud machine ready for "make check". See docs/CLOUD.md.
#
#   bash tools/cloud-setup.sh          install what is missing
#   bash tools/cloud-setup.sh --hook   the same, but only in a Claude Code cloud session (.claude/settings.json)
#
# It signs in to nothing and is safe to run again. Each download must match the checksum written here.
# Downloads go to the system's temporary folder, which the system empties by itself.
set -euo pipefail

if [ "${1:-}" = --hook ] && [ "${CLAUDE_CODE_REMOTE:-}" != true ]; then exit 0; fi
if [ "$(uname -s)" != Linux ]; then
  echo "This is for Linux cloud machines. On a Mac, see the README for what to install." >&2
  exit 2
fi

# Keep Terraform equal to .github/workflows/checks.yml, and the other two to the Makefile.
TERRAFORM=1.17.3
SHELLCHECK=0.12.0
UV=0.12.24
case "$(uname -m)" in
  x86_64)
    arch=x86_64 go_arch=amd64
    terraform_sum=c020da3e2b9e6ab1484119034bfe4233aa2b1669fc10e2455edded020ccd0510
    shellcheck_sum=11b3672390576d2dc9d7172d52d51a90f917100b07e0f840a1a96bcc6bc9294e
    uv_sum=b4dfaef47d491a7296981f8374a4595f55dbf84e8937c8ecd2983574d8bb3da6 ;;
  aarch64 | arm64)
    arch=aarch64 go_arch=arm64
    terraform_sum=f776c79bfd8ab9c2ddef36a2a2c27b8b44f9cd0ab56f7e6ce1e39e5884a985db
    shellcheck_sum=67c620344c90f87fe229844d537bc45499c9e6bb93efeb136d0ccf05b6f51aed
    uv_sum=5231be65f496304623895dacdbf1de8504fec90303684bdf05805aa34414dd21 ;;
  *) echo "No pinned tools for $(uname -m)" >&2; exit 2 ;;
esac

# A system folder is already on everyone's PATH. Without the right to write there, use the home folder.
bin=/usr/local/bin
if [ ! -w "$bin" ]; then
  bin="$HOME/.local/bin"
  mkdir -p "$bin"
  # shellcheck disable=SC2016 # expanded later, by the shell that reads it
  line='export PATH="$HOME/.local/bin:$PATH"'
  for file in "${CLAUDE_ENV_FILE:-}" "$HOME/.bashrc"; do
    [ -n "$file" ] || continue
    grep -qxF "$line" "$file" 2>/dev/null || echo "$line" >>"$file"
  done
  export PATH="$bin:$PATH"
fi

work="$(mktemp -d)"
failed=()

# One blocked address must not stop the other tools, so an install reports failure instead of ending the script.
get() { # address, checksum: leaves the verified file in $work/file
  curl -fsSL --retry 2 --retry-max-time 60 --connect-timeout 20 --max-time 120 -o "$work/file" "$1" &&
    echo "$2  $work/file" | sha256sum --check --quiet
}

terraform_ok() { [ "$(terraform version 2>/dev/null | sed -n '1s/^Terraform v//p')" = "$TERRAFORM" ]; }
get_terraform() {
  get "https://releases.hashicorp.com/terraform/$TERRAFORM/terraform_${TERRAFORM}_linux_$go_arch.zip" "$terraform_sum" &&
    python3 -I -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("terraform", sys.argv[2])' "$work/file" "$work" &&
    install -m 755 "$work/terraform" "$bin/terraform"
}

shellcheck_ok() { grep -qx "version: $SHELLCHECK" <<<"$(shellcheck --version 2>/dev/null)"; }
get_shellcheck() {
  get "https://github.com/koalaman/shellcheck/releases/download/v$SHELLCHECK/shellcheck-v$SHELLCHECK.linux.$arch.tar.gz" "$shellcheck_sum" &&
    tar -xzf "$work/file" -C "$work" "shellcheck-v$SHELLCHECK/shellcheck" &&
    install -m 755 "$work/shellcheck-v$SHELLCHECK/shellcheck" "$bin/shellcheck"
}

# Any uv that can manage Python will do: each script names its own Python and packages.
uv_ok() { grep -q -- --managed-python <<<"$(uv python find --help 2>/dev/null)"; }
get_uv() {
  get "https://github.com/astral-sh/uv/releases/download/$UV/uv-$arch-unknown-linux-gnu.tar.gz" "$uv_sum" &&
    tar -xzf "$work/file" -C "$work" "uv-$arch-unknown-linux-gnu/uv" &&
    install -m 755 "$work/uv-$arch-unknown-linux-gnu/uv" "$bin/uv"
}

# The gateway's tests make their own environment with this exact version.
python_ok() { python3.12 -c 'import ensurepip, venv' >/dev/null 2>&1; }
get_python() {
  local found
  uv python install --quiet 3.12 && found="$(uv python find --managed-python 3.12)" && ln -sf "$found" "$bin/python3.12"
}

# Looked at again after installing: another copy earlier on PATH would still be the one in use.
need() { # name for people, name here
  if "$2_ok"; then return; fi
  "get_$2" || true
  hash -r
  "$2_ok" || failed+=("$1")
}
need Terraform terraform
need shellcheck shellcheck
need uv uv
need "Python 3.12" python

# Terraform finds its plugins through this address, which is not on Claude's standard list.
plugins=reachable
curl -fsS --connect-timeout 5 --max-time 10 -o /dev/null https://registry.terraform.io/.well-known/terraform.json 2>/dev/null ||
  plugins="BLOCKED. Infrastructure checks fail until this environment's network settings allow registry.terraform.io (docs/CLOUD.md)"

if [ ${#failed[@]} -gt 0 ]; then
  echo "Cloud machine NOT ready: ${failed[*]}. Checks that need it will fail. See docs/CLOUD.md, then run: bash tools/cloud-setup.sh"
else
  echo "Cloud machine ready: Terraform $TERRAFORM, shellcheck $SHELLCHECK, $(uv --version), $(python3.12 --version)."
fi
echo "Terraform plugin registry: $plugins."
echo "Use make check WHAT=<folder> for what you changed. What this machine cannot do is in docs/CLOUD.md."
# A session is shown what its hook prints only when the hook succeeds.
[ ${#failed[@]} -eq 0 ] || [ "${1:-}" = --hook ]
