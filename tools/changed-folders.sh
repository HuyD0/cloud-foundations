#!/usr/bin/env bash
# Prints the folders GitHub should check, as a JSON list.
#
#   tools/changed-folders.sh          every folder
#   tools/changed-folders.sh <base>   the ones changed since <base>
#
#   tools/changed-folders.sh <base> push   keep the gateway gate and expand infrastructure changes
set -euo pipefail
# The offline policy tests feed this same function NUL-delimited path records.
pick_folders() {
  local all="$1" event="$2" picked file found folder
  picked=""
  case "$event" in
    push) picked="services/ai-gateway" ;;
    pull_request) ;;
    *) echo "Unsupported event" >&2; exit 1 ;;
  esac
  while IFS= read -r -d '' file; do
    case "$file" in
      *.md) continue ;;
      # These are inputs to the gateway service tests, including on a PR.
      local/gateway/*) picked="$picked services/ai-gateway"; continue ;;
      ai-gateway/models.auto.tfvars) picked="$picked services/ai-gateway" ;;
      # Course stacks have their own checks in the mandatory scripts job.
      local/course/*) continue ;;
    esac
    found=""
    for folder in $all; do
      case "$file" in "$folder"/*) found="$folder" ;; esac
    done
    case "$found" in
      services/*) picked="$picked $found" ;;
      "")
        # A deleted stack is absent from the current folder list. Its files still count.
        case "$file" in
          settings.json | backend.json | stack.sh | tools/check-terraform.sh | \
          *.tf | *.tf.json | *.tfvars | *.tfvars.json | *.hcl | *.tftpl | *.tfvars.example)
            picked="$all"; break ;;
          # Other code, CI and docs have no shared Terraform input.
          *) continue ;;
        esac ;;
      *)
        if [ "$event" = push ]; then picked="$all"; break; fi
        picked="$picked $found" ;;
    esac
  done
  emit_folders "$all" "$picked"
}

emit_folders() {
  # Both lists are space-separated. Never start one pipeline per folder.
  local all="$1" picked="$2" folder list=""
  for folder in $all; do
    case " $picked " in *" $folder "*) list="$list,\"$folder\"" ;; esac
  done
  echo "[${list#,}]"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  cd "$(dirname "$0")/.."
  base="${1:-}"
  all="$(make --silent --no-print-directory folders)"
  if [ -z "$base" ]; then
    # Missing history is the all-folders route.
    emit_folders "$all" "$all"
  else
    changed="$(mktemp)"
    trap 'rm -f "$changed"' EXIT
    git diff --name-only --no-renames --no-ext-diff -z "$base" HEAD -- >"$changed"
    pick_folders "$all" "${2:-pull_request}" <"$changed"
  fi
fi
