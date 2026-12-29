#!/usr/bin/env bash
# Called from the guarded Mac cluster script. No DNS write capability.
set -euo pipefail
cd "$(dirname "$0")"
[[ -n ${KUBECONFIG:-} && ${GITHUB_ACTIONS:-} != true &&
   $(kubectl config current-context) == k3d-foundations &&
   $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}') == https://127.0.0.1:6551 ]] ||
   { echo "Use the local beta Make targets on the Mac." >&2; exit 1; }

app=local-course-tunnel
argo() { kubectl -n argocd "$@"; }
t() { kubectl -n "$app" "$@"; }

case "${1:-}" in
  tls) exec python3 -I origin.py tls ;;
  connect|verify) ;;
  *) exit 2 ;;
esac

# Do not open even the namespace egress rule until the protected origin passes.
../control.sh beta-check
python3 -I verify.py
if [[ $1 == connect ]]; then
  repo=${2:?Published repo required}
  revision=${3:?Pinned commit required}
  [[ $revision =~ ^[a-f0-9]{40}$ && $repo =~ ^https://github.com/[a-zA-Z0-9-]+/cloud-foundations.git$ ]]
  [[ $(argo get application local-course-beta -o jsonpath='{.spec.source.targetRevision}') == "$revision" ]]
  t get secret connector-identity -o name
  kubectl apply -f allow-connector.yaml
  python3 -I probe.py
  sed -e "s|REPO_URL|$repo|g" -e "s/REVISION/$revision/g" \
    -e 's|local/course/tunnel/connector|local/course/beta/tunnel|' ../tunnel/application.yaml | kubectl apply -f -
  argo annotate "application/$app" argocd.argoproj.io/refresh=hard --overwrite
  argo wait "application/$app" --for=jsonpath='{.status.sync.revision}'="$revision" --timeout=120s
fi
[[ $(argo get application "$app" -o jsonpath='{.spec.source.path}') == local/course/beta/tunnel ]] ||
  { echo "Tunnel is not in beta mode." >&2; exit 1; }
argo wait "application/$app" --for=jsonpath='{.status.sync.status}'=Synced --timeout=120s
argo wait "application/$app" --for=jsonpath='{.status.health.status}'=Healthy --timeout=180s
t rollout status deployment/connector --timeout=150s
[[ -z $(t get services,ingresses -o name) ]]
[[ $(t get deploy connector -o jsonpath='{.spec.template.spec.volumes[?(@.name=="rules")].configMap.name}') == beta-origin ]]
t exec deployment/connector -- cloudflared tunnel --config /etc/cloudflared/config.yaml ingress validate
python3 -I verify.py --routes
argo get application "$app"
