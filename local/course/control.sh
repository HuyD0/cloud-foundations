#!/usr/bin/env bash
# Called from cluster.sh after checking the node and creating an isolated kubeconfig.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ -n ${KUBECONFIG:-} && ${GITHUB_ACTIONS:-} != true &&
   $(kubectl config current-context) == k3d-foundations &&
   $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}') == https://127.0.0.1:6551 ]] ||
   { echo "Use the local course Make targets on the Mac." >&2; exit 1; }

k() { kubectl -n local-course "$@"; }
argo() { kubectl -n argocd "$@"; }

backup() {
  umask 077
  [[ -n ${BACKUP:-} && -d $BACKUP && $BACKUP == /* ]] || { echo 'Set BACKUP to a private absolute directory outside Git.' >&2; exit 1; }
  if git -C "$BACKUP" rev-parse --is-inside-work-tree >/dev/null 2>&1; then exit 1; fi
  target=$(mktemp "$BACKUP/course.dump.XXXXXXXX")
  k exec deploy/postgres -- pg_dump -U postgres -d course -Fc >"$target"
  k exec -i deploy/postgres -- pg_restore --list <"$target" >/dev/null
  echo "Backup written to $target"
}

storage() { python3 -I local/course/storage.py "$1"; }

wait_app() {
  local ref="application/$1" pin="$2"
  [[ $pin =~ ^[a-f0-9]{40}$ ]]
  argo wait "$ref" --for=jsonpath='{.status.sync.revision}'="$pin" --timeout=120s
  argo wait "$ref" --for=jsonpath='{.status.sync.status}'=Synced --timeout=120s
  argo wait "$ref" --for=jsonpath='{.status.health.status}'=Healthy --timeout=180s
}

deploy() {
  local component=$1 directory=$2 template=service-application name=local-course
  if [[ $component == course ]]; then template=application; else name="$name-$component"; fi
  sed -e "s|REPO_URL|$repo|g" -e "s/REVISION/$revision/g" -e "s/IMAGE_TAG/$tag/g" \
    -e "s/COMPONENT/$component/g" -e "s/DIRECTORY/$directory/g" \
    "local/course/$template.yaml" | kubectl apply -f -
  argo annotate "application/$name" argocd.argoproj.io/refresh=hard --overwrite
  wait_app "$name" "$revision"
  k rollout status deployment/"$component" --timeout=180s
}

check() {
  local pin app
  storage check
  pin=$(argo get application local-course -o jsonpath='{.spec.source.targetRevision}')
  for app in local-course-postgres local-course local-course-login; do
    [[ $(argo get application "$app" -o jsonpath='{.spec.source.targetRevision}') == "$pin" ]]
    wait_app "$app" "$pin"
  done
  for service in postgres course login; do
    [[ $(k get svc "$service" -o jsonpath='{.spec.type}') == ClusterIP ]]
    k rollout status deployment/"$service" --timeout=120s
  done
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
  argo get application local-course-postgres local-course local-course-login
}

case "${1:-}" in
  tunnel-*) exec local/course/tunnel/control.sh "$@" ;;
  init|restore) python3 -I local/course/provision.py "$1" ;;
  prepare)
    namespace=$(kubectl get namespace local-course --ignore-not-found -o name)
    if [[ -n $namespace ]]; then
      k get pvc course-data -o name
      kubectl apply -f local/course/foundation.yaml
    else
      [[ ${FRESH:-} == yes ]] || { echo "Missing namespace. See the fresh install and recovery guide." >&2; exit 1; }
      prior=$(kubectl get pv -o jsonpath='{.items[?(@.spec.claimRef.namespace=="local-course")].metadata.name}')
      apps=$(argo get applications local-course local-course-login local-course-postgres --ignore-not-found -o name)
      [[ -z $prior && -z $apps ]] || { echo "Existing course resources. Stop and recover." >&2; exit 1; }
      if [[ -z $(kubectl get storageclass course-local-retain --ignore-not-found -o name) ]]; then
        kubectl create -f local/course/storage-class.yaml
      fi
      kubectl create -f local/course/foundation.yaml
      k create -f local/course/claim.yaml
    fi
    ;;
  build|up)
    [[ -n ${APP:-} && -f $APP/deploy/app/Dockerfile ]] || { echo 'Set APP to the reviewed private course checkout.' >&2; exit 1; }
    tag=$(git -C "$APP" rev-parse --verify 'HEAD^{commit}')
    [[ $tag =~ ^[a-f0-9]{40}$ ]]
    image="local.invalid/daily-drill:$tag"
    if [[ $1 == build ]]; then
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
