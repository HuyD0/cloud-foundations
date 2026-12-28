#!/usr/bin/env bash
# Called through local/cluster.sh and local/course/control.sh with a temporary local kubeconfig.
set -euo pipefail
cd "$(dirname "$0")"
[[ -n ${KUBECONFIG:-} && ${GITHUB_ACTIONS:-} != true &&
   $(kubectl config current-context) == k3d-foundations &&
   $(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}') == https://127.0.0.1:6551 ]] ||
   { echo "Use the local tunnel Make targets on the Mac." >&2; exit 1; }

t() { kubectl -n local-course-tunnel "$@"; }
argo() { kubectl -n argocd "$@"; }
fail() { echo "$*" >&2; exit 1; }
app=local-course-tunnel

# A release needs a separate change. Refuse a hostname, private route or origin here.
validate() {
  local rules
  rules=$(grep -Ev '^(#|$)' connector/config.yaml)
  [[ $rules == $'ingress:\n  - service: http_status:404' ]] || fail 'Expected a single catch-all 404 rule.'
  cloudflared tunnel --config connector/config.yaml ingress validate
}

check() {
  local live rules deployed
  deployed=$(argo get application "$app" --ignore-not-found -o name)
  if [[ -n $deployed ]]; then
    argo wait "$deployed" --for=jsonpath='{.status.sync.status}'=Synced --timeout=120s
    argo wait "$deployed" --for=jsonpath='{.status.health.status}'=Healthy --timeout=180s
  fi
  t rollout status deployment/connector --timeout=150s
  t get networkpolicy cloudflare-only -o name
  [[ -z $(t get services,ingresses -o name) ]] || fail 'Unexpected network entry point.'
  rules=$(t get deployment connector -o jsonpath='{.spec.template.spec.volumes[?(@.name=="rules")].configMap.name}')
  [[ $rules == tunnel-rules-* ]] || fail 'Unexpected configuration source.'
  live=$(t get configmap "$rules" -o jsonpath='{.data.config\.yaml}')
  [[ $live == "$(cat connector/config.yaml)" ]] || fail 'The running configuration differs from this checkout.'
  t exec deployment/connector -- cloudflared tunnel --config /etc/cloudflared/config.yaml ingress rule \
    https://course.example.invalid/ 2>&1 | grep -F 'service: http_status:404'
  if [[ -n $deployed ]]; then argo get "$deployed"; else echo 'Staged directly. Argo CD has not adopted the connector.'; fi
  echo 'Connector ready with the catch-all 404 rule.'
}

validate
case "${1:-}" in
  tunnel-prepare)
    [[ -n ${TUNNEL_FILE:-} ]] || fail 'Set TUNNEL_FILE to a private tunnel JSON file.'
    kubectl apply -f foundation.yaml
    python3 -I identity.py ;;
  tunnel-stage|tunnel-up)
    t get secret connector-identity -o name
    if [[ $1 == tunnel-stage ]]; then
      [[ -z $(argo get application "$app" --ignore-not-found -o name) ]] || fail 'Use course-tunnel-up after Argo adoption.'
      kubectl apply -f foundation.yaml
      kubectl apply -k connector
    else
      repo=${2:?Published repo required}
      revision=${3:?Pinned commit required}
      [[ $revision =~ ^[a-f0-9]{40}$ && $repo =~ ^https://github.com/[a-zA-Z0-9-]+/cloud-foundations.git$ ]]
      kubectl apply -f foundation.yaml
      sed -e "s|REPO_URL|$repo|g" -e "s/REVISION/$revision/g" application.yaml | kubectl apply -f -
      argo annotate "application/$app" argocd.argoproj.io/refresh=hard --overwrite
      argo wait "application/$app" --for=jsonpath='{.status.sync.revision}'="$revision" --timeout=120s
    fi
    check
    # When rolling back from beta, remove just its paired network permissions.
    kubectl delete -f ../beta/allow-connector.yaml --ignore-not-found ;;
  tunnel-check)
    if [[ $(argo get application "$app" --ignore-not-found -o jsonpath='{.spec.source.path}') == local/course/beta/tunnel ]]; then
      exec ../beta/control.sh verify
    fi
    check ;;
  *) exit 2 ;;
esac
