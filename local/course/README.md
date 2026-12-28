# Course alpha on the Mac

This is a personal rehearsal for a private web app. The course and **PostgreSQL 17** run
in the [local k3d cluster](../README.md). The Mac can sleep when you are done. No public
address, model calls, hosted registry, paid worker, or scheduled cloud job is needed.

| Stage | Who uses it | Where it runs | What happens when the Mac sleeps |
|---|---|---|---|
| Alpha | The owner | Mac, local database, separate Microsoft web login | Offline |
| Beta today | Invited users | Azure Container Apps with its own identity and data | Stays available |
| Proposed beta | Invited users | A separate hardened Mac deployment behind Cloudflare Tunnel | Offline without a second host |

Existing cloud resources named dev can serve beta. Never assume that name means disposable.
The phone's alpha label still builds a phone app. It does not deploy this website.
Switching on this setup does not move the live domain or transfer any users' progress.

## The parts and the reason for each

1. The private repo owns the Dockerfile, course, server and storage contract. The build uses
   only selected files from a reviewed Git commit and imports the image into k3d. No push.
2. Argo CD reads only [the workload directory](workload) from an exact published Git commit.
   Its project allows a Deployment and internal Service in one namespace. The image tag is the
   private commit, supplied locally. Kubernetes must find it on this machine. Argo can repair
   deployment drift but cannot prune the database, login configuration or volume.
3. [The sign-in proxy](login.yaml) checks the single directory, client, code exchange and
   allowed account IDs. It replaces the browser's identity header. The header convention is
   called forwarded email, but its value comes from Microsoft's stable **oid** claim. Changing
   an email must not change ownership of saved work. The app also requires approval.
   This alpha template treats the selected owners as admins. Never add ordinary learners
   to that list. See [Microsoft's claims reference](https://learn.microsoft.com/entra/identity-platform/id-token-claims-reference).
4. [Network policies and storage](foundation.yaml) deny unsolicited traffic. Only the login
   proxy can contact the app. Only the app can reach the database. The app has no model
   credentials or public egress. The database user can create its own schema in the course
   database and cannot administer the server. The single app replica keeps in-memory limits
   consistent. Postgres and the app replace one pod at a time, so updates can briefly interrupt use.
5. Cluster administrators and anyone who controls Docker on this Mac remain trusted. They
   can bypass network policy with port forwarding or read runtime secrets. Keep untrusted
   builds off the host. Never forward the raw app, database or Kubernetes API to a tunnel.

## Use it after setup

From the shared repo, with Docker Desktop open, run these commands.

```sh
make local-start
make course-check
make course-open
```

Open **http://localhost:18787** in a browser on the Mac. Use the exact name registered with
Microsoft. Control+C closes the local connection. `make local-stop` pauses the whole cluster,
including the test site. Normal starts do not read Key Vault. Argo still contacts GitHub,
and a new sign-in needs Microsoft. The regular local health button checks only the test page.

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
- Run `make course-prepare`. The database and login wait for private settings. For a new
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

Check that Argo reports Synced and Healthy. The course check confirms that anonymous access is denied, the app can read its
PostgreSQL schema and no model is configured. Verify the lesson count after signing in. Also test a fresh browser,
an unapproved account, a forged identity header, a write followed by a read, and the same
read after restarting PostgreSQL. A redirect alone proves only that login started.

A restart keeps the local volume. Deleting the claim, namespace, cluster or Docker data can
destroy it. Before any such operation run `make course-backup BACKUP="$PRIVATE_DIRECTORY"`
with an existing, private directory outside Git. Use encrypted storage. The command checks
the archive index. To prove recovery, restore into a new empty scratch database with
`pg_restore --exit-on-error --no-owner --role=course` as a database administrator after
granting that role schema creation there. Compare row counts and a test record. Never
restore over the running database. Keep a verified off-machine backup before relying on it.

## Plan for taking beta off Container Apps

Keep Microsoft Entra for sign-in and Key Vault for credential recovery. The future request
path is browser → Cloudflare HTTPS → authenticated outbound tunnel → beta sign-in proxy →
beta app → beta PostgreSQL. The Mac is still a single point of failure. A connector on an
unavailable host cannot serve requests. Azure does not automatically take them back.

[The connector example](tunnel.example.yml) has no working hostname or credential. Its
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
