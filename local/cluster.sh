#!/usr/bin/env bash
# Own one local Docker Desktop node. Never inherit a cloud kubeconfig.
set -euo pipefail
cd "$(dirname "$0")/.."
action=${1:-}
node=k3d-foundations-server-0
api=127.0.0.1:6551
argo=v3.6.7
checksum=4ef58c3726ada9932de025ac6891cf473e2aefacfbf4d70b63a44f287947094f

fail() { echo "$*" >&2; exit 1; }
if [[ ${GITHUB_ACTIONS:-} == true && $action != check ]]; then
  fail "Actions may only check the local cluster."
fi
[[ -z ${DOCKER_HOST:-} && $(docker context show) == desktop-linux ]] ||
  fail "Use the local desktop-linux Docker context with DOCKER_HOST unset."
[[ $(docker context inspect desktop-linux --format '{{.Endpoints.docker.Host}}') == unix://* &&
   $(docker info --format '{{.OperatingSystem}}') == "Docker Desktop" ]] ||
  fail "Start Docker Desktop on this Mac."

umask 077
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export KUBECONFIG="$tmp/kubeconfig"

inspect() { docker inspect --type container --format "$1" "$node"; }

check_node() {
  [[ $(inspect '{{index .Config.Labels "foundation.local/managed"}}') == mac ]] ||
    fail "Expected this project's node. Run make local-up to create it."
  # shellcheck disable=SC2016 # Docker expands the Go template variables.
  [[ $(inspect '{{range $p,$v := .HostConfig.PortBindings}}{{$p}}={{range $v}}{{.HostIp}}:{{.HostPort}}{{end}}{{end}}') == "6443/tcp=$api" ]] ||
    fail "Unexpected published ports. Inspect the node before continuing."
}

create_node() {
  k3d cluster create foundations --servers 1 --agents 0 --no-lb \
    --image 'rancher/k3s:v1.35.12-k3s1@sha256:e3b28e9af06f7e25ca4a056d340ef52ca43d47f85b68455b723d72ef4e96a49a' \
    --servers-memory 3g --api-port 127.0.0.1:6551 \
    --runtime-label 'foundation.local/managed=mac@server:0' \
    --k3s-arg '--disable=traefik,servicelb@server:0' \
    --kubeconfig-update-default=false --kubeconfig-switch-context=false --timeout 180s
}

connect() {
  [[ $(inspect '{{.State.Running}}') == true ]] || fail "Run make local-start first."
  k3d kubeconfig get foundations > "$KUBECONFIG"
  [[ $(kubectl config current-context) == k3d-foundations &&
     $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}') == "https://$api" ]] ||
    fail "Unexpected context or API address. Stopping."
  kubectl wait node/"$node" --for=condition=Ready --timeout=90s
}

choose_source() {
  # Only accept a clean GitHub repository identifier. Never send a remote with embedded credentials.
  remote=$(git remote get-url origin)
  remote=${remote#git@github.com:}
  remote=${remote#https://github.com/}
  remote=${remote%.git}
  [[ $remote =~ ^[a-zA-Z0-9-]+/cloud-foundations$ ]] ||
    fail "Expected a GitHub cloud-foundations origin."
  repo="https://github.com/$remote.git"
  revision=$(git rev-parse HEAD)
  branch=$(git symbolic-ref --quiet --short HEAD) || fail "Check out a published branch first."
  [[ $(GIT_TERMINAL_PROMPT=0 git ls-remote "$repo" "refs/heads/$branch" | cut -f1) == "$revision" ]] ||
    fail "Publish this commit or switch to an up-to-date main first."
  git diff --quiet HEAD -- local/ || fail "Commit or set aside local setup edits first."
  if [[ $action == follow ]]; then
    [[ $branch == main ]] || fail "Use an up-to-date main to follow it."
    revision=main
  fi
}

install() {
  curl -fsSL --retry 2 --max-time 120 \
    "https://raw.githubusercontent.com/argoproj/argo-cd/$argo/manifests/core-install.yaml" -o "$tmp/core.yaml"
  (cd "$tmp" && printf '%s  core.yaml\n' "$checksum" | shasum -a 256 -c -)
  kubectl create namespace argocd --dry-run=client -o yaml | kubectl apply -f -
  kubectl apply --server-side -n argocd -f "$tmp/core.yaml"
  kubectl apply -f local/namespace.yaml
  kubectl -n argocd rollout status deployment --timeout=300s
  kubectl -n argocd rollout status statefulset --timeout=180s
  sed -e "s|REPO_URL|$repo|g" -e "s/REVISION/$revision/g" local/application.yaml | kubectl apply -f -
  kubectl -n argocd annotate application/local-smoke argocd.argoproj.io/refresh=hard --overwrite
  kubectl -n argocd wait application/local-smoke --for=jsonpath='{.status.sync.revision}'="$(git rev-parse HEAD)" --timeout=120s
}

check() {
  kubectl -n argocd wait deployment/argocd-repo-server deployment/argocd-redis \
    deployment/argocd-applicationset-controller --for=condition=Available --timeout=120s
  kubectl -n argocd rollout status statefulset/argocd-application-controller --timeout=120s
  kubectl -n argocd wait application/local-smoke --for=jsonpath='{.status.sync.status}'=Synced --timeout=120s
  kubectl -n argocd wait application/local-smoke --for=jsonpath='{.status.health.status}'=Healthy --timeout=120s
  kubectl -n local-smoke rollout status deployment/welcome --timeout=120s
  [[ $(kubectl -n local-smoke get svc welcome -o jsonpath='{.spec.type}') == ClusterIP ]] ||
    fail "The web service must stay internal."
  kubectl get --request-timeout=15s --raw /api/v1/namespaces/local-smoke/services/http:welcome:80/proxy/ |
    grep -F '<title>Local foundations</title>' >/dev/null || fail "The local page did not respond as expected."
  kubectl -n argocd get application local-smoke
  echo "The local page answered through Kubernetes."
}

case "$action" in
  up|follow)
    choose_source
    if ! docker container inspect "$node" >/dev/null 2>&1; then create_node; fi ;;
  course-up|course-tunnel-up|course-beta-up|course-beta-connect) choose_source ;;
  course-beta-prepare|course-beta-init|course-beta-restore|course-beta-check|course-beta-backup|course-beta-verify|course-beta-tls) ;;
  course-tunnel-prepare|course-tunnel-stage|course-tunnel-check) ;;
  course-init|course-restore|course-prepare|course-build|course-check|course-open|course-backup|start|stop|check|status|open|dashboard) ;;
  *) fail "Use make help for local commands." ;;
esac
check_node
if [[ $action == stop ]]; then
  k3d cluster stop foundations
  exit
fi
case "$action" in
  up|follow|start)
    if [[ $(inspect '{{.State.Running}}') != true ]]; then k3d cluster start foundations --timeout 180s; fi ;;
esac
connect
case "$action" in
  course-beta-connect|course-beta-verify|course-beta-tls)
    local/course/beta/control.sh "${action#course-beta-}" "${repo:-}" "${revision:-}" ;;
  course-*) local/course/control.sh "${action#course-}" "${repo:-}" "${revision:-}" ;;
  up|follow) install; check ;;
  start|check) check ;;
  status)
    kubectl -n argocd get pods
    kubectl -n argocd get application local-smoke -o 'custom-columns=TARGET:.spec.source.targetRevision,REVISION:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status,PROBLEM:.status.conditions[*].message'
    kubectl -n local-smoke get deployment,service
    docker stats --no-stream "$node" ;;
  dashboard)
    # Core uses this isolated Kubernetes identity. Keep the admin UI on loopback.
    kubectl config set-context --current --namespace=argocd >/dev/null
    cli=$(command -v argocd || true)
    if [[ -z $cli ]]; then cli="$HOME/.local/bin/argocd"; fi
    [[ -x $cli ]] || fail "Install the matching Argo CD CLI first."
    echo "Argo CD Core on http://127.0.0.1:18080 for 30 minutes. Control+C closes it."
    timeout -k 5 1800 "$cli" admin dashboard --namespace argocd --address 127.0.0.1 --port 18080 || [[ $? == 124 ]] ;;
  open) kubectl -n local-smoke port-forward --address 127.0.0.1 service/welcome 18080:80 ;;
esac
