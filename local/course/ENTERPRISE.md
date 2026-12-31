# Taking the web apps to work

Start with a clean company environment and fictional accounts. Reuse reviewed
application releases, deployment templates and acceptance tests. Leave personal
accounts, app bundles, domains, certificates, tunnels, Terraform state, backups
and learner data behind.

| Part | Daily Drill | BotLane Play |
|---|---|---|
| Release | Build the course container from a reviewed app commit. Pin its image digest. | Use the standalone browser release, its manifest and the Go server image. |
| Sign-in | Use the company directory. Choose a trusted sign-in adapter for the platform. | Use platform sign-in or the documented company proxy. Require authentication before the server. |
| Progress | Select the app's Azure Tables or SQL store. On Databricks follow the app's Lakebase guide. | Browser storage is the default. Optional cross-device progress currently uses the Azure hosting profile with its built-in sign-in and a separate table. |
| AI | Keep the tutor off until the company approves a model, limits and access. | Use the company gateway only if approved. Keep the offline option available. |
| Delivery | Run the same save, restart, refusal and restore checks in company CI. | Verify the release manifest against an independently reviewed hash and run the server checks before promotion. |

## Shortest path

For an Azure team, use each app's documented Azure setup with its own managed
identity, table grants and approved registry. The Mac's certificate and local
relay are for the personal installation. A managed identity can replace them.
Use separate company Terraform state, domain and access groups. Give only the
required group access. Make an explicit decision about lesson defaults, tutor
access and recovery administrators.

For a Kubernetes team, use the application repositories' deployment templates
and a company registry. Replace the local image import, local storage class,
login agent, Mac queue and Cloudflare route with approved equivalents.
The local Argo CD overlays use images already on one node and cannot be
deployed unchanged to a multi-node cluster. Preserve the rule that the exact
image tested in staging is promoted, with no rebuild.

Daily Drill's company content belongs in the app's documented overlay. Use its
`docs/PORTING.md` for the Databricks option or `deploy/app/README.md` for a
container. Do not assume a personal directory ID identifies the same person
in another directory. Start with company identities and an empty store. Any
approved import needs a reviewed identity mapping and a full rehearsal.

BotLane Play's `docs/PORTING.md` keeps company settings in `enterprise/` and
the release unchanged. Use `server/azure/README.md` for Azure-specific progress.
Keep `PLAY_PROGRESS` off behind a generic Kubernetes proxy. Its Azure integration
trusts platform identity headers. Supporting it elsewhere requires a verified
identity integration first. The bundled game in a shared homepage is a separate
deployment from that standalone server.

## Acceptance before rollout

Use two administrators and two learners. Check that neither learner can read
the other's work or grant access, removed users stay blocked and lesson access
does not silently grant tutor use. Save a step, restart, restore an independent
backup and compare the result. For Play, confirm the chosen progress mode on a
second device. Test a denied sign-in, then rehearse rollback without losing new
work. Keep company secrets and test evidence outside the release.
