#!/usr/bin/env bash
# Called from cluster.sh after checking the node and creating an isolated kubeconfig.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ -n ${KUBECONFIG:-} && ${GITHUB_ACTIONS:-} != true &&
   $(kubectl config current-context) == k3d-foundations &&
   $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}') == https://127.0.0.1:6551 ]] ||
   { echo "Use the local course Make targets on the Mac." >&2; exit 1; }

ns=local-course
src=local/course
action=${1:-}
if [[ $action == beta-* ]]; then
  ns=local-course-beta
  src=local/course/beta
  action=${action#beta-}
  case "$action" in prepare|init|restore|up|check|backup) ;; *) exit 2 ;; esac
fi
render() {
  if [[ $ns == local-course && $1 == application ]]; then
    kubectl kustomize local/course
  else
    sed "s/local-course/$ns/g" "local/course/$1.yaml"
  fi
}
k() { kubectl -n "$ns" "$@"; }
argo() { kubectl -n argocd "$@"; }

# Never return a dump of a database the site no longer writes to.
profile=postgres
support_pin=
select_store() {
  local source selection shared store pin tier=alpha target=local/course/tables/workload
  source=$(argo get application "$ns" -o jsonpath='{.spec.source.path}')
  if [[ $ns == local-course-beta ]]; then
    tier=beta
    target=local/course/tables/beta
  fi
  selection="$HOME/Library/Application Support/foundations-web/$tier-tables.json"
  shared="$HOME/Library/Application Support/foundations-web/alpha-shared.json"
  store=tables
  if [[ $tier == alpha && $source == local/database/daily-drill ]]; then
    [[ ! -e $selection && ! -L $selection ]] || exit 1
    selection=$shared
    target=$source
    store=shared
  elif [[ $tier == alpha ]]; then
    [[ ! -e $shared && ! -L $shared ]] || exit 1
  fi
  if [[ $source == "$target" ]]; then
    pin=$(argo get application "$ns" -o jsonpath='{.spec.source.targetRevision}')
    support_pin=$(python3 -I - "$selection" "$pin" <<'PYTHON'
import json, os, pathlib, re, sys
p = pathlib.Path(sys.argv[1])
if p.is_symlink() or p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077:
    sys.exit("Check the private storage selection.")
v = json.loads(p.read_text())
if v["revision"] != sys.argv[2] or not re.fullmatch("[0-9a-f]{40}", v["support"]):
    sys.exit("Check the two storage pins.")
print(v["support"])
PYTHON
)
    if [[ $tier == beta ]]; then
      [[ $(argo get application "$ns-login" -o jsonpath='{.spec.source.path}') == local/course/home/proxy &&
         $(argo get application "$ns-login" -o jsonpath='{.spec.source.targetRevision}') == "$pin" ]] || exit 1
    fi
    profile=$store
  else
    [[ ! -e $selection && ! -L $selection ]] || exit 1
    if [[ $tier == alpha ]]; then
      [[ $source == local/course/workload ]] || exit 1
    else
      [[ $source == local/course/beta/workload || $source == local/course/home/workload ]] || exit 1
    fi
    [[ $(k get deployment course -o jsonpath='{.spec.template.spec.containers[?(@.name=="course")].env[?(@.name=="DRILL_DATABASE_URL")].valueFrom.secretKeyRef.name}') == course-runtime ]] || exit 1
  fi
}

tables() {
  if [[ $ns == local-course-beta ]]; then
    k exec -i deploy/course -c course -- python -B - "$1" --beta <local/course/tables/runtime.py
  else
    k exec -i deploy/course -c course -- python -B - "$1" <local/course/tables/runtime.py
  fi
}

# The running website must really save there, or the copy would be of the wrong database.
saves_in_shared() {
  k exec deploy/course -- python -c '
import os, re
if not re.fullmatch(r"postgresql\+psycopg://drill_alpha_app:[0-9a-f]{64}@postgres\.data\.svc\.cluster\.local:5432/drill_alpha",
                    os.environ["DRILL_DATABASE_URL"]):
    raise SystemExit("The website saves somewhere else. Nothing was copied.")'
}

backup() {
  umask 077
  [[ -n ${BACKUP:-} && -d $BACKUP && $BACKUP == /* ]] || { echo 'Set BACKUP to a private absolute directory outside Git.' >&2; exit 1; }
  if git -C "$BACKUP" rev-parse --is-inside-work-tree >/dev/null 2>&1; then exit 1; fi
  if [[ $profile == tables ]]; then
    target=$(mktemp "$BACKUP/course.tables.json.gz.XXXXXXXX")
    if ! tables backup >"$target" || ! gzip -t <"$target"; then
      rm -f -- "$target"
      echo 'Table backup failed. Keep the current image.' >&2
      return 1
    fi
    echo "Backup written to $target"
    return
  fi
  local part where=$ns database=course
  if [[ $profile == shared ]]; then
    where=data
    database=drill_alpha
    saves_in_shared || return 1
  fi
  # The name is taken first, so it can never be an older backup's. Until the copy is whole and checked, that file is
  # empty and the copy has a name nothing counts as a backup.
  target=$(mktemp "$BACKUP/${ns#local-}.dump.XXXXXXXX")
  part="$BACKUP/.part.${target##*.}"
  if ! kubectl -n "$where" exec deploy/postgres -- pg_dump -U postgres -d "$database" -Fc >"$part" ||
    ! kubectl -n "$where" exec -i deploy/postgres -- pg_restore --list <"$part" >/dev/null ||
    ! mv -f -- "$part" "$target"; then
    rm -f -- "$part" "$target"
    echo 'Database backup failed. Keep the current image.' >&2
    return 1
  fi
  echo "Backup written to $target"
}

storage() { python3 -I local/course/storage.py "$1" "$ns"; }

wait_app() {
  local ref="application/$1" pin="$2"
  [[ $pin =~ ^[a-f0-9]{40}$ ]]
  argo wait "$ref" --for=jsonpath='{.status.sync.revision}'="$pin" --timeout=120s
  argo wait "$ref" --for=jsonpath='{.status.sync.status}'=Synced --timeout=120s
  argo wait "$ref" --for=jsonpath='{.status.health.status}'=Healthy --timeout=180s
}

deploy() {
  local component=$1 directory=$2 template=service-application name="$ns"
  if [[ $component == course ]]; then template=application; else name="$name-$component"; fi
  render "$template" | sed -e "s|local/course/|$src/|g" -e "s|REPO_URL|$repo|g" -e "s/REVISION/$revision/g" -e "s/IMAGE_TAG/$tag/g" \
    -e "s/COMPONENT/$component/g" -e "s/DIRECTORY/$directory/g" | kubectl apply -f -
  argo annotate "application/$name" argocd.argoproj.io/refresh=hard --overwrite
  wait_app "$name" "$revision"
  k rollout status deployment/"$component" --timeout=180s
}

check() {
  local pin app expected
  storage check
  pin=$(argo get application "$ns" -o jsonpath='{.spec.source.targetRevision}')
  for app in "$ns-postgres" "$ns" "$ns-login"; do
    expected=$pin
    if [[ $profile != postgres && ( $app == "$ns-postgres" || ( $app == "$ns-login" && $ns == local-course ) ) ]]; then
      expected=$support_pin
    fi
    [[ $(argo get application "$app" -o jsonpath='{.spec.source.targetRevision}') == "$expected" ]]
    wait_app "$app" "$expected"
  done
  for service in postgres course login; do
    [[ $(k get svc "$service" -o jsonpath='{.spec.type}') == ClusterIP ]]
    k rollout status deployment/"$service" --timeout=120s
  done
  if [[ $profile == tables ]]; then
    [[ $(k get svc course-route -o jsonpath='{.spec.type}') == ClusterIP ]]
    k rollout status deployment/course-route --timeout=120s
    tables check
    return
  fi
  if [[ $profile == shared ]]; then saves_in_shared; fi
  k exec deploy/course -- python -c '
import json, os, urllib.request, psycopg
with urllib.request.urlopen("http://127.0.0.1:8787/api/health", timeout=10) as response:
    h = json.load(response)
if h.get("access") != "signed_out" or not h["ok"] or h.get("owner"):
    raise SystemExit("Unexpected anonymous access")
if os.getenv("DRILL_HOSTED_MODEL") or os.getenv("DRILL_HOSTED_API_KEY") or os.getenv("OLLAMA_MODEL"):
    raise SystemExit("Unexpected model configuration")
url = os.environ["DRILL_DATABASE_URL"].replace("postgresql+psycopg:", "postgresql:", 1)
try:
    with psycopg.connect(url, connect_timeout=3) as conn:
        conn.execute("SELECT 1 FROM drill.docs LIMIT 1")
except Exception:
    raise SystemExit("Course database unavailable") from None
print("Course ready with PostgreSQL and sign-in required. AI disabled.")'
  argo get application "$ns-postgres" "$ns" "$ns-login"
}

case "$action" in
  check|backup|open) select_store ;;
  prepare|init|restore|up)
    if [[ $ns == local-course ]]; then
      [[ ! -e "$HOME/Library/Application Support/foundations-web/alpha-tables.json" &&
         ! -e "$HOME/Library/Application Support/foundations-web/alpha-shared.json" &&
         $(argo get application "$ns" --ignore-not-found -o jsonpath='{.spec.source.path}') != local/course/tables/workload &&
         $(argo get application "$ns" --ignore-not-found -o jsonpath='{.spec.source.path}') != local/database/daily-drill ]] ||
        { echo "Use the Alpha storage recovery guide." >&2; exit 1; }
    else
      [[ ! -e "$HOME/Library/Application Support/foundations-web/beta-tables.json" &&
         ! -L "$HOME/Library/Application Support/foundations-web/beta-tables.json" &&
         $(argo get application "$ns" --ignore-not-found -o jsonpath='{.spec.source.path}') != local/course/tables/beta ]] ||
        { echo "Use the Beta storage recovery guide." >&2; exit 1; }
    fi ;;
esac
case "$action" in
  tunnel-*) exec local/course/tunnel/control.sh "$@" ;;
  init|restore) python3 -I local/course/provision.py "$action" --namespace "$ns" ;;
  prepare)
    namespace=$(kubectl get namespace "$ns" --ignore-not-found -o name)
    if [[ -n $namespace ]]; then
      k get pvc course-data -o name
      render foundation | kubectl apply -f -
    else
      [[ ${FRESH:-} == yes ]] || { echo "Missing namespace. See the fresh install and recovery guide." >&2; exit 1; }
      prior=$(kubectl get pv -o jsonpath='{.items[?(@.spec.claimRef.namespace=="'"$ns"'")].metadata.name}')
      apps=$(argo get applications "$ns" "$ns-login" "$ns-postgres" --ignore-not-found -o name)
      [[ -z $prior && -z $apps ]] || { echo "Existing course resources. Stop and recover." >&2; exit 1; }
      if [[ -z $(kubectl get storageclass course-local-retain --ignore-not-found -o name) ]]; then
        kubectl create -f local/course/storage-class.yaml
      fi
      render foundation | kubectl create -f -
      render claim | k create -f -
    fi
    ;;
  build|up)
    [[ -n ${APP:-} && -f $APP/deploy/app/Dockerfile ]] || { echo 'Set APP to the reviewed private course checkout.' >&2; exit 1; }
    tag=$(git -C "$APP" rev-parse --verify 'HEAD^{commit}')
    [[ $tag =~ ^[a-f0-9]{40}$ ]]
    image="local.invalid/daily-drill:$tag"
    if [[ -f "$HOME/Library/Application Support/foundations-web/config.json" ]]; then
      [[ $action != build ]] || { echo 'Managed web builds come from CI.' >&2; exit 1; }
      current=$(argo get application "$ns" -o jsonpath='{.spec.source.kustomize.images[0]}')
      [[ $current == "local.invalid/course=$image" ]] ||
        { echo 'For web image changes use the managed release controller.' >&2; exit 1; }
    fi
    if [[ $action == build ]]; then
      # Only committed build inputs. Never copy a developer's checkout or publish an image.
      git -C "$APP" archive "$tag" -- deploy/app/Dockerfile deploy/app/Dockerfile.dockerignore \
        src content-packs .claude/skills/vet-ai-use-case pyproject.toml uv.lock |
        docker --context desktop-linux build -f deploy/app/Dockerfile --build-arg VERSION="$tag" -t "$image" -
      k3d image import "$image" --cluster foundations
      exit
    fi
    repo=${2:?Published repo required}
    revision=${3:?Pinned commit required}
    [[ $revision =~ ^[a-f0-9]{40}$ && $repo =~ ^https://github.com/[a-zA-Z0-9-]+/cloud-foundations.git$ ]]
    docker exec k3d-foundations-server-0 crictl inspecti "$image" >/dev/null ||
      { echo 'Run make course-build for this app commit first.' >&2; exit 1; }
    k get secret database-bootstrap course-runtime login-runtime login-allowlist -o name >/dev/null
    k get pvc course-data -o name
    # Before adopting an existing database, take an independent, readable dump.
    db=$(k get deployment postgres --ignore-not-found -o name)
    marker=$(k get configmap course-storage --ignore-not-found -o name)
    if [[ -z $marker ]]; then
      if [[ -n $db ]]; then
        [[ $(k get deployment postgres -o jsonpath='{.spec.template.spec.volumes[?(@.name=="data")].persistentVolumeClaim.claimName}') == course-data ]]
        backup
      elif [[ $(k get pvc course-data -o jsonpath='{.status.phase}') != Pending ]]; then
        echo "Found an existing disk without its database. Inspect it before proceeding." >&2
        exit 1
      fi
    fi
    if [[ $ns == local-course-beta ]]; then
      k get secret beta-tls -o name
      k get configmap beta-host -o name
    fi
    storage start
    deploy postgres postgres
    storage bound
    deploy course workload
    deploy login proxy
    check ;;
  check) check ;;
  open)
    check
    echo 'Open http://localhost:18787 on the Mac. Control+C closes it.'
    k port-forward --address 127.0.0.1 service/login 18787:4180 ;;
  backup) backup ;;
  *) exit 2 ;;
esac
