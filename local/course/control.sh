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

check() {
  argo wait application/local-course --for=jsonpath='{.status.sync.status}'=Synced --timeout=120s
  argo wait application/local-course --for=jsonpath='{.status.health.status}'=Healthy --timeout=180s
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
  argo get application local-course
}

case "${1:-}" in
  init|restore) python3 -I local/course/provision.py "$1" ;;
  prepare)
    kubectl apply -f local/course/foundation.yaml
    kubectl apply -f local/course/login.yaml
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
    k rollout status deployment/postgres --timeout=180s
    sed -e "s|REPO_URL|$repo|g" -e "s/REVISION/$revision/g" -e "s/IMAGE_TAG/$tag/g" \
      local/course/application.yaml | kubectl apply -f -
    argo annotate application/local-course argocd.argoproj.io/refresh=hard --overwrite
    argo wait application/local-course --for=jsonpath='{.status.sync.revision}'="$revision" --timeout=120s
    check ;;
  check) check ;;
  open)
    check
    echo 'Open http://localhost:18787 on the Mac. Control+C closes it.'
    k port-forward --address 127.0.0.1 service/login 18787:4180 ;;
  backup)
    umask 077
    [[ -n ${BACKUP:-} && -d $BACKUP && $BACKUP == /* ]] || { echo 'Set BACKUP to a private absolute directory outside Git.' >&2; exit 1; }
    if git -C "$BACKUP" rev-parse --is-inside-work-tree >/dev/null 2>&1; then exit 1; fi
    target=$(mktemp "$BACKUP/course.dump.XXXXXXXX")
    k exec deploy/postgres -- pg_dump -U postgres -d course -Fc >"$target"
    k exec -i deploy/postgres -- pg_restore --list <"$target" >/dev/null
    echo "Backup written to $target" ;;
  *) exit 2 ;;
esac
