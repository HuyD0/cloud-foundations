#!/usr/bin/env bash
# The trusted bootstrap is the only process that needs network administration.
set -euo pipefail
if [[ $(id -u) == 0 ]]; then
  dns=$(awk '/^nameserver / {print $2; exit}' /etc/resolv.conf)
  [[ $dns =~ ^[0-9.]+$ ]]
  nft -f - <<RULES
table inet ci {
  chain inbound {
    type filter hook input priority filter; policy drop;
    iifname "lo" accept
    ct state established,related accept
  }
  chain outbound {
    type filter hook output priority filter; policy drop;
    oifname "lo" accept
    ct state established,related accept
    ip daddr $dns udp dport 53 accept
    ip daddr $dns tcp dport 53 accept
    ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/3 } reject
    meta nfproto ipv4 tcp dport 443 accept
  }
}
RULES
  export HOME=/home/runner USER=runner LOGNAME=runner
  exec setpriv --reuid=runner --regid=runner --clear-groups --no-new-privs --bounding-set=-all \
    /bin/bash "$0" "$@"
fi

[[ $(id -un) == runner && $PWD == /home/runner ]]
grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status
grep -Eq '^CapBnd:[[:space:]]+0+$' /proc/self/status
[[ ! -e /var/run/docker.sock && ! -e /Users && ! -e ~/.kube && ! -e ~/.azure ]]
unset ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT
if [[ ${1:-} == test ]]; then
  curl -fsS --max-time 20 https://api.github.com/zen >/dev/null
  ./bin/Runner.Listener --version
  exit 0
fi
[[ ${1:-} == listen ]]
IFS= read -r config
exec ./bin/Runner.Listener run --jitconfig "$config"
