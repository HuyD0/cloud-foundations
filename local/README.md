# Run a small Kubernetes cluster on a Mac

Use the Mac to try a deployment without touching the cloud. This setup serves one tiny
[test page](smoke/index.html). Daily Drill, its database and the AI gateway stay where they are.
The cluster has no public website. An [optional tunnel rehearsal](course/tunnel/README.md) starts with a 404 response for every request. The [protected beta](course/beta/README.md) can then be connected without publishing DNS.

For a private course with local PostgreSQL, see [the optional alpha setup](course/README.md). It has separate Argo CD applications for PostgreSQL, the website and sign-in. The disk stays outside Argo CD.

A [shared database](database/README.md) for several apps is prepared and tested. It is not
installed, and a merge does not install it.

The optional [Mac AI gateway](gateway/README.md) runs outside Kubernetes. MLflow uses its own
database and login on the course PostgreSQL instance. Pausing the cluster also pauses local
trace storage. After resuming, run `make gateway-check`. Give the gateway its own tunnel when
publishing it. Keep the course connector separate. See [when to share a tunnel](gateway/README.md#when-to-share-a-tunnel).

## Everyday use

Run these commands in the shared checkout on the Mac. The first install is below.

| I want to | Run |
|---|---|
| Resume after stopping | `make local-start` |
| See the revision, pods, CPU and memory | `make local-status` |
| Test the running site end to end | `make local-check` |
| View it | `make local-open`, then open <http://127.0.0.1:18080> on the Mac. Control+C closes the port |
| Give memory back to Docker | `make local-stop` |

**Healthy** means the application is ready. **Synced** means Argo CD sees the same resources in
Kubernetes as in Git. A check also fetches the page through the Kubernetes API, so a green result
means the site answered. Use `local-status` to see which commit it is serving.

When the Mac sleeps or shuts down, the site and Mac runners are unavailable. Jobs can queue.
The cloud apps keep running independently. After waking, start Docker Desktop and run
`make local-check`. Use `make local-start` if the cluster is stopped. Stop it before a big
local build if memory is tight. Pausing keeps the images and cluster data on disk.

## View Argo CD Core

Use the matching Argo CD CLI in PATH or `~/.local/bin/argocd`. Run `make local-dashboard`
and open [Applications](http://127.0.0.1:18080/applications) on this Mac. Use the
applications link if a browser lands on a login form. Core uses the local Kubernetes
identity. No separate Argo account is configured. The admin page is limited to loopback
for 30 minutes. Anyone able to use that local port can act with those permissions.
Close it with Control+C when done. Stop `make local-open` first if it is using the same
port. Never route the dashboard through the course tunnel.

## First install or rebuild

Use a trusted checkout of this public repository. The default Docker context must be the
local `desktop-linux` Unix socket. The script refuses a Docker host override. Start Docker
Desktop, then run the following in the checkout. Docker Desktop usually supplies kubectl.

```sh
brew install k3d
kubectl version --client       # if absent, brew install kubernetes-cli
docker context show
docker system df
df -h .
make local-up
make local-check
```

This was tested with k3d 5.9.0, Kubernetes 1.35.12 and Argo CD Core 3.6.7 on Apple silicon.
The first run downloads images and a checksum-verified installation file. It needs internet access
and space for the images. It starts one node with a 3 GiB memory limit inside Docker Desktop.
That limit is a ceiling. Check actual use with `make local-status`. The Mac still uses power
and disk. No cloud compute, model calls, paid runners or new subscriptions are required.

## What happens when I change something?

1. [The script](cluster.sh) creates or resumes just the `foundations` cluster.
   [k3d](https://k3d.io/stable/) runs K3s, a small Kubernetes distribution, inside Docker.
   A temporary kubeconfig selects the local API on `127.0.0.1:6551`. Your normal context stays put.
2. It installs [Argo CD Core](https://argo-cd.readthedocs.io/en/stable/operator-manual/core/)
   and applies the [namespace limits](namespace.yaml) and [Git source and permissions](application.yaml).
   Core runs the controllers without a permanent Argo CD web server or admin login.
3. Argo CD reads the public repository anonymously over HTTPS. It uses Kustomize to turn
   [the smoke folder](smoke/kustomization.yaml) into a ConfigMap containing the page, a
   Deployment that runs a small web server, and an internal Service giving it a stable address.
   The separate GitHub runner has no deployment step.
4. Argo CD checks Git repeatedly. It repairs manual changes and removes resources it manages
   when removed from Git. The project allows only those three kinds in `local-smoke`.
   The namespace enforces restricted pods, blocks outgoing connections and disallows
   NodePort and load balancer services. The page has no mounted Kubernetes token.

**Try a change.** Edit `smoke/index.html`, run `kubectl kustomize local/smoke` from the repo root,
and review the result. Commit and push a trusted branch. From that branch run `make local-up`.
It pins the published commit. Later pushes and uncommitted edits do not change the running site.
Use `make local-check` and `make local-open` to check it. Keep the page title used by the health
check, or change the check in the same review.

**After review.** To follow future merges automatically, switch to an up-to-date `main` and run
`make local-follow` once. Only changes under `local/smoke/` are deployed automatically.
The cluster script, permissions and Argo CD installation change only when you rerun the
setup. Use `make local-up` again to return to a fixed revision. To roll a bad site change back,
revert it in Git and review the revert. A manual Kubernetes edit will be undone by Argo CD.

## Where each part belongs

| Part | Responsibility |
|---|---|
| This folder | Mac cluster, Argo CD, isolation rules and disposable test page. No Terraform state. `make deploy` and `make destroy` leave it alone |
| [Azure](../azure/README.md), [app hosting](../app-hosting/README.md) and [domains](../app-domains/README.md) | Existing Terraform, identity, hosting, HTTPS and DNS. Keep Entra sign-in and Key Vault in their current flows |
| [AI gateway](../ai-gateway/README.md) and [Foundry](../foundry/README.md) | Existing hosted gateway, model access, budgets and usage tracking. The Mac pod has no Azure managed identity |
| [Google Cloud](../gcp/README.md) | Terraform provisions the project, budget and federated access for Azure workloads. The Mac inherits no Google credentials |
| [Databricks](../databricks/README.md) and [its gateway](../databricks-gateway/README.md) | Workspace, catalog, model routing and trace storage stay in the existing stacks. For traces use `make query SQL="from calls"` against the local copy |
| Private app repositories | Self-hosted runners build and test app code. App images, app infrastructure and release decisions belong to each app |

Keep cloud credentials, private keys, personal settings, kubeconfigs and Terraform state out of
Git and the cluster. The Mac runner is trusted software with local Docker access. The health
check reads cluster state using temporary admin credentials, so review its code like an
administrator script. No Azure, Google or Databricks credentials are passed to the job.
See [cost rules](../docs/COSTS.md) before adding any live integration.

To move a real service later, start with its existing image and Kubernetes manifests in the
app repo. Give it a separate namespace and Argo project, a reviewed image digest, an identity
and a tested backup and restore plan for persistent data. Check the target platform's storage,
ingress and sign-in requirements. The demo is disposable and does not back up databases.

## GitHub Actions

Public pull requests keep running offline checks on GitHub's Linux machines. Keep the Mac
runners registered only with trusted private repositories. [GitHub explains the risk](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners).

Once the companion workflow is on the private app's default branch, the owner can select
**Actions → Check local foundations → Run workflow** on `main`. It needs the existing
`CHECKS_ON_MAC=true` setting and an online Apple silicon runner. It checks out a reviewed,
fixed commit of this repository and runs `make local-check`. It never starts or deploys the
cluster. Update the workflow's pinned commit in a separate review when the check changes.
The pinned check version and the version of the deployed page are independent.

## If something breaks

- **Docker or port errors.** Check `docker context show`, `docker ps` and
  `lsof -nP -iTCP:18080 -sTCP:LISTEN`. Leave other services alone. The gateway can keep port 8080.
- **OutOfSync or Unknown.** Read `make local-status`, check GitHub connectivity and verify
  the chosen revision still contains `local/smoke/`. If the Mac is offline, the last site
  may keep answering while Git refreshes fail. There is no external uptime monitor.
- **Inspect directly.** `docker exec k3d-foundations-server-0 kubectl -n argocd get pods`
  uses the bundled local client. For the site use `-n local-smoke get events` instead.
- **Upgrade.** Review the release notes and new SHA-256 for the official Core manifest.
  Update the version and checksum together in `cluster.sh`. Test the change with `make local-up`.
  Changing the K3s image or node limits requires recreating the node.
- **Remove permanently.** Verify the cluster name with `k3d cluster list` and back up anything
  you added. Only if you want all data in this cluster gone, run `k3d cluster delete foundations`.
  Run `make local-up` to recreate it from Git. Never use a global Docker cleanup for this.
