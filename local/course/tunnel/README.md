# Stage a Cloudflare Tunnel on the Mac

This connector is a rehearsal for a separate beta website. A named tunnel gives
Cloudflare a way to reach an outbound connection from the Mac. Three decisions are
independent.

| Decision | Current setting | Why |
|---|---|---|
| Is the connector online? | One pod when the cluster is running | Check transport and recovery before making a site public |
| Which application receives requests? | None. The only rule returns HTTP 404 | A connected tunnel cannot accidentally forward to alpha |
| Where does the live name point? | Existing DNS stays in place | Visitors keep using the current host during rehearsal |

A green connector means it can talk to Cloudflare. It says nothing about a website,
sign-in or a database. When the Mac sleeps the connector goes offline. A standard
named tunnel requires no continuously running cloud server. The Mac still uses power.

Keep this connector dedicated to the course. Cloudflare supports multiple services on one
tunnel, but the AI gateway needs an independent credential and restart procedure. See
[when to share a tunnel](../../gateway/README.md#when-to-share-a-tunnel).

This is the initial mode and the rollback target. After [connecting protected beta](../beta/README.md),
one exact hostname matches the beta HTTPS gateway. All other names still return 404.
The tunnel check then runs the beta verification automatically. DNS remains separate.

## Normal use

In the shared checkout on the Mac with Docker Desktop running, use the following.

```sh
make local-start
make course-tunnel-check
make course-check
```

The first check validates the configuration, waits for a ready connector, checks its
mounted rule and verifies that its namespace has no Service or Ingress. The second
checks the **separate** local alpha. Use `make local-stop` to pause the whole cluster
when nobody needs it. This also pauses alpha and the smoke test.

## Who manages what

* Cloudflare owns the named tunnel. Use a short name describing the application, stage
  and host. A tunnel name is a label. The UUID identifies the tunnel independently of DNS.
* The Mac installs [the namespace and network rules](foundation.yaml) and creates an
  immutable Kubernetes Secret from a local tunnel file. Keep the file in a restricted
  directory on encrypted storage. It lets someone run this connector. The account
  certificate has much wider access and must stay out of Kubernetes.
* [Argo CD](application.yaml) reconciles the [connector](connector) at a reviewed
  Git commit. Its project can manage just Deployments and ConfigMaps in one namespace.
  It cannot declare DNS, a Service, an Ingress, a Secret, network rules or storage.
  Deployments can mount namespace secrets, so review changes before advancing the pin.
* [Terraform](account/main.tf) can adopt the existing account object separately.
  Its optional root has no record or route resources and sits outside bulk deployments.

## Bootstrap once

First install [the local cluster](../../README.md). Use an approved Cloudflare account
with an active zone and a current `cloudflared` CLI. Check the account for an existing
tunnel and locate its credential before creating anything. Skip creation when restoring.
Use a private backup of the original credential for the same tunnel.

The commands below are for a **new** locally managed tunnel. Set `TUNNEL_NAME` to
a unique internal label. The CLI opens a one-time browser authorization. In the browser
check the account and zone carefully. Keep any printed authorization link private.
Use a temporary home so the new management certificate stays separate from any
certificate already on the Mac.

```sh
umask 077
private="$HOME/Library/Application Support/foundations-tunnel"
mkdir -p -m 700 "$private"
export TUNNEL_FILE="$private/connector.json"
session=$(mktemp -d)
HOME="$session" cloudflared tunnel login
cert="$session/.cloudflared/cert.pem"
cloudflared tunnel --origincert "$cert" list
```

Only if you have checked that this is the right account, the name is unused and the
file is new, continue. Run each command individually and stop on any failure.

```sh
test ! -e "$TUNNEL_FILE" && cloudflared tunnel --origincert "$cert" create --credentials-file "$TUNNEL_FILE" "${TUNNEL_NAME:?Choose a tunnel name}"
chmod 600 "$TUNNEL_FILE"
make course-tunnel-prepare
make course-tunnel-up
make course-tunnel-check
cloudflared tunnel --origincert "$cert" list --name "$TUNNEL_NAME"
unlink "$cert"
```

Remove only the temporary account certificate created for this session, including
after a failed setup. Removing a local file does not revoke a leaked credential.
[Review Cloudflare's credential guidance](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/tunnel-permissions/)
if a copy may have escaped. Do not put credentials, identifiers, state or plans in Git.

The prepare command creates the credential once and refuses to replace it. A rebuilt
cluster needs the original tunnel file and a repeat of prepare. Normal updates use
`make course-tunnel-up` from a clean published branch. The command checks the local node
and pins the reviewed commit. Before first publication, `make course-tunnel-stage` can
apply the same files directly on the Mac. It refuses an existing Argo application.

## Optional Terraform adoption

This step is separate from connecting. The CLI-created tunnel works without it.
To manage the account object through Terraform, review the independent root in
`local/course/tunnel/account` first. Use an account-scoped tunnel management token
without DNS permissions through the provider's `CLOUDFLARE_API_TOKEN` environment
variable. Keep it out of shell history. A connector JSON file cannot act as that token.

Keep `account_id`, `tunnel_id` and the existing `name` in an ignored, owner-only
`terraform.tfvars` in that directory. The first two values correspond to AccountTag
and TunnelID. Never paste the secret itself into Terraform. Keep state private.

```sh
cd local/course/tunnel/account
terraform init
terraform validate
terraform plan
```

Expect **one import and zero additions, changes or deletions** on first adoption.
Stop on any other plan. Apply only after review and approval. Plans after adoption should
be empty. The import binds the existing ID and the resource guards against destruction.
This root is for adoption only. A credential rotation needs a separate, reviewed process.

## Diagnosis and recovery

* If the connector is down, check Docker, cluster health, the local Secret and egress
  to Cloudflare over UDP or TCP 7844. Only cluster DNS and the documented global IPv4
  tunnel destinations are allowed. Compare with
  [Cloudflare's firewall list](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/tunnel-with-firewall/)
  when addresses change. Avoid opening general internet access to fix a failed probe.
* If the wrong commit was selected, go back to the previous reviewed published commit
  and rerun the deployment. Leave the namespace, credential and course data intact.
  Do not remove the tunnel or recreate the database as a troubleshooting step.
* Before a future release, follow the [beta release gates](../README.md#release-gates).
  A separate, protected beta origin, explicit network permission and a reviewed routing
  change are required. Verify authenticated saves and denials before requesting a
  DNS decision. Keep the earlier origin available for rollback and avoid split writes.
