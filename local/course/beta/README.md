# Protected beta rehearsal on the Mac

For the optional shared Beta on Azure Tables, follow the [separate move and recovery guide](../../../course-beta-tables/README.md). The owner-only PostgreSQL installation below stays available for recovery.

For a website with an existing app list and saved progress, start with the [shared website rehearsal](../home/README.md).

Use beta to test the future host without redirecting the public site. The Mac runs a
second copy of the reviewed course image, a fresh PostgreSQL database and a separate
login. Signing in to the existing public address still goes to the current host until
an explicit DNS decision. Do not follow a beta callback in a public browser during
this rehearsal. A real browser would send it to the current host.

## The path and its boundaries

| Component | What it does |
|---|---|
| Cloudflare connector | Initiates connections from its own namespace. One exact private setting selects the hostname. Every other host receives 404. |
| TLS gateway | Presents a locally issued certificate to the connector. Accepts the one Host value and drops incoming identity headers. |
| OAuth2 Proxy | Listens on the pod's loopback interface. Validates the Entra token, nonce, PKCE and approved directory object ID. Uses an HTTPS-only, host-only cookie for 15 minutes. |
| Course | Accepts the proxy identity and still enforces application approval. No hosted model is configured. |
| PostgreSQL | Accepts only the beta course pod. Its retained disk, credential and backups are separate from alpha. |

The tunnel reads a private CA for this origin only. The Mac and browser do not need
to trust this CA. Neither the connector nor the course receives the TLS private key.
The [network policies](allow-connector.yaml) permit only the connector pods to reach
the beta login over TCP 8443. There is no direct route to the raw app, database, alpha
or Argo CD. Cluster and Docker administrators remain trusted. Keep untrusted jobs off
this machine. This is a single computer. Sleep, disk failure or loss of connectivity
can interrupt service.

## Check an existing installation

From the shared checkout on the Mac, run the following with Docker Desktop running.

```sh
make local-start
make course-beta-check
make course-beta-verify
```

The first course check covers the three beta applications, database identity and
internal services. Verification also opens a temporary loopback port, validates TLS
and the correct Entra client, tests a wrong host, fake identity headers and a denied
callback, then checks both rules in the running connector. It never follows the
redirect to the public host. `make course-tunnel-check` detects the active connector
mode. Use `make local-dashboard` to view Argo CD Core locally.

## Update an existing Beta

Use [web release promotion](../RELEASES.md#promote-the-exact-alpha) after the owner
approves the matching healthy web Alpha. This reuses the exact tested image and keeps
the separate Beta database, identity and route. The setup commands below are for the
initial installation.

For the shared move, [compare both administrators and the restored learner records](../home/README.md#preserve-both-administrators-and-existing-learners).
Leave this standard one-owner bootstrap in place for recovery.

## Reproduce the setup

First follow the [local cluster](../../README.md) and [isolated connector](../tunnel/README.md)
guides. Start with the deny-all connector. Review the [alpha setup](../README.md) for
the app image, account and vault prerequisites. Use the same reviewed source for
both images when comparing behavior. Leave the existing public registration intact.

1. Prepare separate [Entra](login/main.tf) and [vault](vault/main.tf) Terraform roots.
   In `login/terraform.tfvars.json`, set `directory` and `hostname`. Use one lowercase
   hostname. In `vault/terraform.tfvars.json`, set `subscription`, a new `vault` and
   `location`. Use the CLI identities for the intended external tenant and subscription.
   Initialize and review each plan separately. Only apply with approval. Expect a
   registration, service principal and sign-in scopes in one plan, a resource group,
   Standard vault and one Secrets Officer role in the other. Protect the local state.
2. Use an owner-only ignored `private.json` here. Provide the external `directory`,
   existing sign-in `flow`, one approved Google-linked object ID in `owners`, and the
   same beta `vault` and `hostname`. This rehearsal starts with a single administrator.
   Do not put learners on an admin list. Do not copy alpha or production credentials.
3. With approval, run the following from the repository root. Linking is additive and
   checks the full client list afterward. Initialization writes two credentials to
   Key Vault and creates private local Secrets. Vault operations can cost money.

```sh
python3 -I local/course/provision.py link --namespace local-course-beta
make course-beta-prepare FRESH=yes
make course-beta-init
make course-beta-tls
```

Use `FRESH=yes` only for an intentionally empty installation. An existing namespace
with a missing claim stops setup. On recovery from existing vault entries, use
`make course-beta-restore` with approval instead of initialization. That restores
credentials only. Recover data separately from a verified backup. TLS setup creates
an immutable private origin configuration and a one-year leaf certificate. Its
temporary signing key is discarded. There is no change to public trust or DNS.

4. Set `APP` to the reviewed private app checkout. Run these commands on a published
   shared commit. Build once if the image has not already been imported.

```sh
make course-build APP="$APP"
make course-beta-up APP="$APP"
make course-beta-connect
make course-beta-verify
```

The controller pins PostgreSQL, the course and login in order. The connect step
rechecks the protected origin, grants the narrow network path and runs a temporary
[probe](probe.py) with the connector's network policy and no credentials. It tests
certificate validation and the sign-in redirect and confirms that direct access to
both databases, both apps and alpha login is blocked. Only then does it change the
existing connector application to the beta overlay. Cloudflare DNS, tunnel creation
and the hosted deployment remain outside these commands.

## Recovery and release

* Set `BACKUP` to a private absolute directory outside Git reserved for beta. Use
  `make course-beta-backup BACKUP="$BACKUP"` before upgrades and after important work.
  The command verifies the dump index. Rehearse a restore into a fresh database, check
  a saved lesson and keep a verified off-machine copy before relying on this host.
  There is no automatic backup. Retain cannot protect against losing the local node.
* Rotate the Entra credential before its 180-day expiry. Update the dedicated vault and
  runtime Secret, roll the proxy and verify sign-in before retiring the previous value.
  For TLS renewal, stage a second certificate and trust bundle during a maintenance
  window. Verification warns in the final 14 days. Never disable certificate checks.
* To disconnect beta, run `make course-tunnel-up` on a published shared checkout.
  This restores the deny-all route and removes the connector-to-login policies.
  Data and credentials remain in place. Verify with `make course-tunnel-check`.
* Before inviting anyone, verify a browser login, logout, approval and save/reload
  through a separately approved staging address. Rehearse the data decision and
  rollback with a single writable host. A tunnel connection and an OAuth redirect
  alone cannot prove the full public path. Follow the [release gates](../README.md#release-gates)
  before making any DNS decision.
