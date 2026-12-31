#!/usr/bin/env bash
# Prints the folders GitHub should check, as a JSON list.
#
#   tools/changed-folders.sh          every folder
#   tools/changed-folders.sh <base>   the ones changed since <base>
#
# When in doubt it says every folder: a file outside the folders, such as settings.json, may matter to all.
set -euo pipefail
cd "$(dirname "$0")/.."
base="${1:-}"
all="$(make --silent --no-print-directory folders)"

if [ -z "$base" ]; then
  picked="$all"
else
  # Keep odd filenames intact, and let a failed diff stop the job before reading its output.
  changed="$(mktemp)"
  trap 'rm -f "$changed"' EXIT
  git diff --name-only --no-renames --no-ext-diff -z "$base" HEAD -- >"$changed"
  picked=""
  if [ ! -s "$changed" ]; then picked="$all"; fi
  while IFS= read -r -d '' file; do
    case "$file" in
      docs/*.md) continue ;;
      # The mandatory scripts job tests the course, Mac runners and Alpha controller.
      local/course/* | tests/course*-test.py | tools/alpha.py | tools/alpha_replay.py | tests/alpha-test.py | \
      runners/runner.py | runners/manage.py | runners/README.md | tests/runner-test.py) continue ;;
      # The service suite also imports the local gateway and reads its fixtures.
      local/gateway/*) picked="$picked services/ai-gateway"; continue ;;
      ai-gateway/models.auto.tfvars) picked="$picked services/ai-gateway" ;; # its tests read this file
    esac
    case "$file" in
      */*) ;;
      *.md) continue ;;
    esac
    found=""
    for folder in $all; do
      case "$file" in "$folder"/*) found="$folder" ;; esac
    done
    if [ -z "$found" ]; then picked="$all"; break; fi
    picked="$picked $found"
  done <"$changed"
fi

list=""
for folder in $all; do
  case " $(echo "$picked" | tr '\n' ' ') " in *" $folder "*) list="$list,\"$folder\"" ;; esac
done
echo "[${list#,}]"
