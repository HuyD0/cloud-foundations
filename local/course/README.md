# Course alpha on the Mac

See the [enterprise handoff](ENTERPRISE.md) for Daily Drill and BotLane Play. The [isolated Beta tables guide](../../course-beta-tables/README.md) covers existing learners.

For a website with an existing app list and saved progress, start with the [shared website rehearsal](home/README.md).

The default setup runs the course and **PostgreSQL 17** in a
[local k3d cluster](../README.md). The optional Tables profiles keep the web app
on the Mac and store progress in separate Azure accounts. The Mac can sleep when you are done. No public
address, model calls, hosted registry, paid worker, or scheduled cloud job is needed.

| Stage | Who uses it | Where it runs | What happens when the Mac sleeps |
|---|---|---|---|
| Web Alpha | The owner | Mac, separate Microsoft web login, PostgreSQL or Alpha Tables | Offline |
| Public website | Signed-in users, subject to course rules | Azure Container Apps and the original tables | Stays available |
| Mac web Beta | Owner by default, known accounts after reviewed migration | Separate sign-in, PostgreSQL or Beta Tables | Offline without a second host |

Existing cloud resources named dev can serve beta. Never assume that name means disposable.
The phone's alpha label still builds a phone app. It does not deploy this website.
Switching on this setup does not move the live domain or transfer any users' progress.

## Optional Alpha storage switch

The [Alpha storage guide](../../course-tables/README.md) covers the independent
Azure tables, rehearsal and separately approved move. The default installation
below uses PostgreSQL. Check the Alpha source path in Argo CD to identify the
active store. With `local/course/tables/workload`, the web app runs on the Mac
but saves in Azure. Internet access is then required for lessons. The local
database stays available for recovery. The login, public site and Beta are unchanged.
Use `make course-check` and `make course-backup` from the matching reviewed version.
The optional profile tests storage directly and keeps the three-failure threshold.
Do not use the initial PostgreSQL provisioning instructions for a switched site.

## The parts and the reason for each

1. The private repo owns the Dockerfile, course, server and storage contract. The build uses
   only selected files from a reviewed Git commit and imports the image into k3d. No push.
2. Terraform prepares the optional [Entra registration](login/main.tf) and
   [dedicated vault](vault/main.tf). The private setup step puts credentials in the cluster.
   Argo CD keeps three workloads in sync with an exact published commit. The web image
   comes from the private commit supplied locally. Kubernetes must find it on this Mac.
3. [The sign-in proxy](proxy/login.yaml) checks the single directory, client, code exchange and
   allowed account IDs. It replaces the browser's identity header. The header convention is
   called forwarded email, but its value comes from Microsoft's stable **oid** claim. Changing
   an email must not change ownership of saved work. The app also requires approval.
   This alpha template treats the selected owners as admins. Never add ordinary learners
   to that list. See [Microsoft's claims reference](https://learn.microsoft.com/entra/identity-platform/id-token-claims-reference).
4. [Network policies](foundation.yaml) deny unsolicited traffic. Only the login
   proxy can contact the app. Only the app can reach the database. The app has no model
   credentials or public egress. The database user can create its own schema in the course
   database and cannot administer the server. The single app replica keeps in-memory limits
   consistent. Postgres and the app replace one pod at a time, so updates can briefly interrupt use.
5. Cluster administrators and anyone who controls Docker on this Mac remain trusted. They
   can bypass network policy with port forwarding or read runtime secrets. Keep untrusted
   builds off the host. Never forward the raw app, database or Kubernetes API to a tunnel.

## Routine updates

Once installed, use the [managed web release guide](RELEASES.md) for automatic Alpha,
approved Beta and image recovery. The build and setup commands below are for initial
provisioning. Argo CD tracks the deployment configuration separately from the app image.
A healthy, synchronized selection may be older than the latest app commit. A verified
Alpha and an explicitly approved private Beta both wait in the Mac build queue.
A phone or guide update can leave the tested Alpha eligible for Beta if the
[website comparison and both sets of checks](RELEASES.md#when-main-has-moved) pass.
The public site, learner data and login rules have separate approval steps.

For shared Beta, follow the [separate sign-in and approval checks](home/README.md#preserve-both-administrators-and-existing-learners).
Never add learners to the rehearsal owner setting.

## If Alpha briefly goes offline during a build

The web pod checks the database and the signed-out health response every five seconds.
Each check has a five-second deadline. On Alpha, three **consecutive** failures take
the pod out of service. Two misses followed by a pass keep it available and reset
the count. Three immediate failures spaced five seconds apart take about ten seconds
from the first check. Three timeouts can take about fifteen seconds. Scheduling delays
can add time. A real outage can still cause errors while the pod is receiving traffic.

After removal, two consecutive successes restore service. A readiness failure does
not restart the app. The restart rule, login checks and database permissions stay
the same. Both Beta profiles keep the stricter one-failure rule. A stalled Mac or
a failed login service can still interrupt any local site.

From the repository root, check the configuration offline with `kubectl` and `uv` installed
and the pinned test packages cached.

```sh
kubectl kustomize local/course
uv run --offline --script tests/course-test.py
uv run --offline --script tests/course-beta-test.py
```

The first command prints the Alpha Argo CD resources. The tests check the rendered
Deployment against the original, including the database command and both Beta profiles.
Look for the message that only Alpha course readiness changes. Run `make course-check`
on the Mac to verify the actual site. Check the course Deployment in Argo CD for
`readinessProbe.failureThreshold` set to `3`. Review the pod's **Events** and **Ready**
condition alongside the login and PostgreSQL pods. A missed check can leave a warning
even when the site stays ready. Keep credentials and visitor details out of reports.

### Apply or undo just the Alpha setting

The [Alpha setup](kustomization.yaml) combines the standard application with
[its readiness override](alpha-readiness.yaml). Beta uses the standard application
directly. Normal web releases update only the image, preserving this setting.
An existing installation needs a separate configuration update. Merging this file
alone does not change the running application.

For an existing site, wait for any release to finish, take a private backup and
verify the current image and all three application pins. In the local Argo CD
application `local-course`, compare the active source with the rendered Alpha source.
Keep the existing repository, path, revision and image. Apply only the reviewed
`spec.source.kustomize.patches` entry after approval. Stop if there are other
patches or the starting threshold differs from one. Never apply the placeholder
image or change the shared workload to update Alpha. Expect a brief interruption
while the single web pod is replaced.

To roll back, remove only that exact entry after checking the image and revision
again. Confirm that the course returns to one failure, all three applications are
Synced and Healthy, and `make course-check` passes. Keep the disk in place. For a
permanent rollback also revert the setup change before rebuilding the site.

## What Argo CD owns

The browser goes through the login proxy to the course. The course reads and writes
PostgreSQL. Start them in reverse order so each service has what it needs.

| Application | Directory and resources | What happens when a file disappears |
|---|---|---|
| `local-course-postgres` | [PostgreSQL](postgres), internal Service and first-start SQL | No automatic removal |
| `local-course` | [Web Deployment and internal Service](workload) | Argo may remove tracked web resources |
| `local-course-login` | [OAuth2 Proxy](proxy), internal Service and retry page | No automatic removal |

Each app has its own project restricted to the shared repository, local namespace and
approved resource types. All three repair drift and refuse resources tracked by another
app. The two [supporting apps](service-application.yaml) also disable pruning and mark
resources to survive an Argo delete. There is no cascading deletion finalizer. Never
force a sync or use replace to resolve a conflict. Check ownership first.

The Mac prepares the namespace, quota, network policies, [disk claim](claim.yaml),
storage identity record and runtime secrets separately. Argo cannot manage those secrets,
claims or cluster resources through these projects. A deployment can still mount secrets
in its namespace. Review every Git pin as trusted code. Keep private settings out of Git.

## Which site should I open?

* **On the Mac**, use the localhost address below for the private course Alpha.
  On an iPhone, localhost means the phone itself. Safari can report that it cannot
  connect even when the Mac is healthy. Keep the Mac listener on loopback.
* **On a phone**, if Browser Alpha is installed, open its separate approved HTTPS
  address in Safari. Choose Google on the Microsoft sign-in page. Check for **ALPHA**
  and the expected seven-character version on **Your apps**, then choose **Daily Drill**.
  This preview has its own tunnel, test profiles and database. Use fictional data.
  Its sign-in can share the Mac registration. Preserve both callback addresses and
  the private Terraform override when reviewing any login change.
* **For regular lessons**, use the live website. Neither preview displays live
  progress. Checking a phone preview alone cannot confirm a data migration.

## Use it after setup

From the shared repo, with Docker Desktop open, run these commands.

```sh
make local-start
make course-check
make course-open
```

Open **http://localhost:18787** in a browser on the Mac. Use the exact name registered with
Microsoft. Select **Google** on the Microsoft page and use the approved Google account.
If there is a saved account picker, choose **Use another account** first if needed.
An email code can sign in a different directory identity. The proxy will then deny access
before the course sees a request. Choose **Choose an account** on the retry page or open
the root address in a private window. Do not reload the callback, share its URL, or add
a second administrator to fix sign-in. If access still fails, privately compare the
successful sign-in's object ID with the approved Google-linked identity, then check the
application approval separately.

Control+C closes the local connection. `make local-stop` pauses the whole cluster,
including the test site. Normal starts do not read Key Vault. Argo still contacts GitHub,
and a new sign-in needs Microsoft. The regular local health button checks only the test page.

## Adopt an existing local database

Use the shared repo on a reviewed, published branch with the original Mac cluster running.
Set `APP` to the existing, trusted private app checkout. Use its existing image tag to
keep the web version fixed. Choose a private directory outside Git on encrypted storage.

```sh
PRIVATE_DIRECTORY="$HOME/Library/Application Support/foundations-backups/alpha"
mkdir -p -m 700 "$PRIVATE_DIRECTORY"
make course-backup BACKUP="$PRIVATE_DIRECTORY"
# Prove this backup restores in a scratch database before proceeding.
make course-up APP="$APP" BACKUP="$PRIVATE_DIRECTORY"
make course-check
```

Do not repeat initialization. First adoption takes another dump and checks its index
before changing the existing database. It uses the same Deployment name, data path,
volume and credentials. The [storage check](storage.py) confirms the two-way binding,
changes only that volume's reclaim policy to **Retain** and records both Kubernetes
identifiers in an immutable local ConfigMap. The original storage class stays in place.
The command waits for PostgreSQL and its disk, then the web app, then the proxy.
Reopen the local connection if the proxy rolls over.

If setup stops, keep the disk and backups. Inspect the first failing application.
Resolve the problem and rerun the same command. A missing claim, changed identity or
deleting volume needs recovery first. Never delete the storage record to silence a failure.

## First install

- Run the [local cluster installation](../README.md) first. Check `df -h .` and Docker disk
  space. Leave room for swap and a database backup. A local-path claim requests 2 GiB but
  does not impose a hard disk ceiling. This is a single machine with no automatic failover.
- Work from an up-to-date published branch. Set `APP` to the path of a trusted private
  checkout. Review its HEAD, including the Dockerfile. Uncommitted edits are excluded.
- Create a separate web registration in the same **external** directory as the live users.
  Put only the directory ID in `login/terraform.tfvars` as `directory`. In `login/`,
  run `terraform init`, `terraform plan` and review the three resources. This optional root
  has local state and is excluded from bulk deployments. Only after approval apply the plan.
  It grants basic sign-in scopes to this client. Never reuse the live registration's secret.
- Use [the optional dedicated alpha vault](vault/main.tf) to keep passwords away from
  service identities that can read other vaults. Sign in to Azure as the intended owner.
  In `vault/terraform.tfvars.json`, supply the subscription ID as `subscription`, a new
  globally unique `vault` name and a `location`. Initialize and review this independent
  Terraform root. After approval, it creates one resource group, a standard vault with
  deletion protection and a Secrets Officer assignment for the signed-in owner.
  Check inherited roles too. An administrator able to change roles remains trusted.
  No secret values belong in these files. Protect both local state files and keep them
  in separate private storage before changing machines.
- Keep these four settings in an ignored, owner-readable `local/course/private.json` file.
  Use `directory` for the external directory ID, `flow` for the chosen sign-in flow ID,
  `owners` for the list of approved owner's directory object IDs and `vault` for the
  secret vault name. Check who can read secrets in that vault first. Back up local state
  privately. Never put IDs, secrets, database files or account lists in a pull request.
- With approval, run `python3 -I local/course/provision.py link` to add just this client
  to the existing sign-in flow. Confirm the live client remains on it. Check membership
  again if the original sign-up stack ever replaces that flow.
- Only for an intentionally empty installation, run `make course-prepare FRESH=yes`.
  This creates policies and a claim with a [retaining storage class](storage-class.yaml).
  A Pending claim is expected until PostgreSQL starts. The normal `make course-prepare`
  refreshes policies and refuses to recreate a missing claim in an existing namespace. For a new
  setup, with approval run `make course-init` **once**. It creates a random database
  password and a 180-day application credential, stores both in Key Vault and sends the
  runtime values to Kubernetes on standard input. Vault operations can incur a small fee.
  Local secrets persist inside Docker. A partial failure needs inspection before retrying.
  Never initialize fresh passwords over an existing volume. For a rebuilt cluster with
  existing vault entries use `make course-restore` instead, with approval for vault reads.
  This restores **credentials only**. It does not restore progress.
- Run the following from the shared repo. The first command builds the image. The second
  sets the Git and app versions independently and waits for healthy pods.

```sh
make course-build APP="$APP"
make course-up APP="$APP"
make course-open
```

To update, review the new app and shared commits, then repeat the build and deployment.
To roll back, pin the previous reviewed versions and repeat after checking database
compatibility. The shared branch must still point to the chosen published revision.
For a login credential rotation, create the replacement first, update the vault and
runtime secret, restart the proxy and verify a new sign-in before retiring the old credential.
Changing a vault entry alone does not update an existing pod or PostgreSQL role.

## Verify and recover

Run `make course-check`. All three applications must show Synced and Healthy at the
same revision. This also checks the original storage identities and Retain policy. The course check confirms that anonymous access is denied, the app can read its
PostgreSQL schema and no model is configured. Verify the lesson count after signing in. Also test a fresh browser,
an unapproved account, a forged identity header, a write followed by a read, and the same
read after restarting PostgreSQL. A redirect alone proves only that login started.

Retain keeps the disk after accidental claim deletion. Rebinding requires manual recovery.
If a claim disappears, stop writes, locate the released volume by its original identity
and preserve the data before attempting to rebind. Do not initialize an empty replacement.
A disk on the local k3d node can still be lost if the node, cluster, Docker data or Mac
is removed. Retention cannot undo a bad database write. Before any destructive operation run `make course-backup BACKUP="$PRIVATE_DIRECTORY"`
with an existing, private directory outside Git. Use encrypted storage. The command checks
the archive index. To prove recovery, restore into a new empty scratch database with
`pg_restore --exit-on-error --no-owner --role=course` as a database administrator after
granting that role schema creation there. Compare row counts and a test record. Never
restore over the running database. Keep a verified off-machine backup before relying on it.
No backup is scheduled. Take a new one before upgrades and after important work.

For a template-only edit, the proxy reads its page at startup. After sync, restart the
login Deployment in the verified local context and reopen the connection. Avoid changing
the PostgreSQL major version in place. Take a backup and rehearse its migration separately.
Rolling back YAML does not reverse SQL changes.

## Stage the connection

The [isolated tunnel guide](tunnel/README.md) covers the CLI, the fourth course Argo
application, optional Terraform adoption and recovery. The staged connector returns 404
for every host. It has no path to alpha. Check it with `make course-tunnel-check`.

The [protected beta guide](beta/README.md) covers the next step, including the separate
login and vault, private HTTPS origin, network checks, backup and rollback. It leaves DNS
and the hosted app alone.

## Plan for taking beta off Container Apps

Keep Microsoft Entra for sign-in and Key Vault for credential recovery. The future request
path is browser → Cloudflare HTTPS → authenticated outbound tunnel → beta sign-in proxy →
beta app → beta PostgreSQL. The Mac is still a single point of failure. A connector on an
unavailable host cannot serve requests. Azure does not automatically take them back.

[The future host example](tunnel.example.yml) is separate from the staged Kubernetes rules. It has no working hostname or credential. Its
dedicated port must have a protected beta proxy before a connector can use it. Do not
point it at alpha. Check the rules offline from the repository root.

```sh
cloudflared tunnel --config local/course/tunnel.example.yml ingress validate
cloudflared tunnel --config local/course/tunnel.example.yml ingress rule https://course.example.invalid/
cloudflared tunnel --config local/course/tunnel.example.yml ingress rule https://other.example.invalid/
```

The first URL must match only the intended proxy. The second must return the 404 rule.
These checks make no route or DNS change. The actual hostname, connector and credentials
belong in the private configuration. Keep a default deny rule for unmatched hosts.

## Release gates

This proxy is for **localhost only**. The local callback and cookie policy are unsuitable for
public traffic. A tunnel carries requests, it does not replace authentication or backups.

1. Use a separate namespace, volume, database role, backup destination and application
   registration. Pin a reviewed release from main. Build a hardened profile with the exact HTTPS callback, secure cookies, a strict
   hostname, short sessions, the original account restrictions and separate admin roles.
   Keep the existing Azure login, DNS ownership proof and certificate working for rollback.
2. Route only to the sign-in proxy. Store the connector credential outside Git. Test a
   protected staging address after separate approval. Verify login, logout, denied access,
   forged headers, cold starts, backups and what happens when the Mac sleeps. Never expose
   an unauthenticated quick tunnel. See [Cloudflare's access guide](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/).
3. Decide whether beta starts fresh or migrates. For a migration, rehearse a read-only
   export, verify ownership and approvals, plan a final write freeze and compare counts.
   For a fresh start, preserve the previous service and data until retention is agreed.
4. Ask before changing DNS. Coordinate with the existing app-domains checks, which expect
   the Azure address. Record the original DNS target, rollback steps and how any new
   writes will be reconciled. Never run two writable copies as the same live service.
