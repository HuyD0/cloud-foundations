# Move a gateway without moving its clients twice

**Review stage only.** The existing cloud gateway is still the live service. Nothing here redirects phones.
There is no default site, identity, credit balance, tunnel ID or cluster credential in this repository.
Use this guide from a full, reviewed checkout. Keep the private folder outside Git and cloud sync.

## What runs where

| Part | This host | Enterprise |
|---|---|---|
| Phone API | One Python 3.12 worker on a private Unix socket | The existing container and API |
| Caller address | One Cloudflare address, only behind the dedicated connector | Existing Azure forwarding rules |
| Service identity | Entra application with a local certificate | Managed identity |
| Records and budgets | Same Azure spending table as the cloud service | Same storage interface |
| Traces | MLflow in the worker with an isolated PostgreSQL database | Existing Databricks MLflow writer |
| Process management | Three independent login agents for database transport, worker and tunnel | The hosting platform |

The phone never sees the database or identity service. The API, App Attest, price checks, device revocation,
provider adapters and streaming format come from the same committed Python package. Keep the platform
pieces here. No macOS imports belong in the shared service. An enterprise deployment can omit the local
settings and keep the existing image, identity and tracing. A different trusted ingress needs its own
tested address policy. Scaling beyond one worker requires a shared challenge and request-limit store.

The new worker records only the [gateway's allowed fields](../../services/ai-gateway/service/traces.py).
It uses the [MLflow SQL store](https://mlflow.org/docs/latest/self-hosting/architecture/backend-store/)
directly. There is no listening MLflow UI, SQL warehouse, second PostgreSQL instance, or change to
Databricks access. Existing experiments, grants and the course's own trace pipeline stay in place.
Model charges, Azure table operations, disk, electricity and backups still matter. A stopped cluster can
interrupt trace collection. The spending table, not tracing, controls whether a request can run.

## Local trace retention

**Off by default.** A trace records a call's timing and usage. Keep enough history to investigate
a slow release and reconcile credits. Use `TRACE_RETENTION_DAYS` at maintenance time. Missing or
zero disables expiry. The example of 90 days is a suggestion. No task runs on a timer.
Use a reviewed staged release with the local database configured.

1. Preview with `make gateway-retention TRACE_RETENTION_DAYS=90`. Review the eligible count
   and UTC cutoff. This writes a private receipt. It leaves all traces in place. The current UTC
   month stays available for credit estimates even if you choose a shorter window.
2. Only with explicit deletion approval, plan downtime. Stop this gateway with `make gateway-stop`.
   Run `make gateway-expire TRACE_RETENTION_DAYS=90` within one hour of preview. The same window
   and exact same selection are required. A new preview replaces the old one.
3. The command makes a backup and tests a scratch restore before deleting anything. Leave space for
   both. If a batch fails, recheck the remaining count with a fresh preview. No automatic retry.
   Follow the install and reconnect steps for the reviewed release. Check the gateway and preview again.

Only the configured apps' own `gateway.call` and `device.call` traces in the private local MLflow
store qualify. [MLflow deletion](https://mlflow.org/docs/latest/genai/tracing/observe-with-traces/delete-traces/)
is permanent in that store. Backups, separate artifact files, Azure logs, the historical archive,
Databricks records and spending tables have separate lifetimes. Expiry does not promise erasure of
every copy or immediate disk space recovery. To recover a mistake, restore to a clean isolated
database using the verified snapshot. Keep the original until recovery is confirmed.

### Who can read these records

PostgreSQL enforces direct access. The gateway has its own restricted login and database on the
shared instance. Keep the socket and backups private. [Unity Catalog OSS](https://unitycatalog.io/docs/explanation/models-and-mlflow/)
can govern a registered model or curated data published through that catalog. Using PostgreSQL for
catalog metadata alone gives no control over MLflow's direct connection. For enterprise reporting,
publish a minimized aggregate table or assess [read-only federation](https://learn.microsoft.com/en-us/azure/databricks/query-federation/postgresql)
with a separate reporting role, network review and compute approval. Keep PostgreSQL private.

## A. Review offline

Run `make check`. The tests use mocked providers. For the extra database rehearsal, cache the exact
runtime and the pinned PostgreSQL image first. Respect the local download limit. The image matches
the apps' database. No model, tenant or real cluster is needed.

```sh
uv pip install --target "$(mktemp -d)/deps" --python 3.12 --only-binary :all: -r local/gateway/requirements.txt
docker pull postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325
make gateway-db-test
```

The test uses disposable, network-isolated databases, writes a synthetic trace, checks course isolation,
restores a dump into a scratch database, then rebuilds on an empty instance. To update the Mac lock,
review the service pins first and compile `local/gateway/requirements.in` with uv on the target platform,
Python 3.12 and `--only-binary :all:`. Review the diff and repeat both checks.

## B. Identity and local installation, after approval

1. Confirm that other sessions have no active Terraform operations or competing changes. Review the exact
   commit and private folder permissions. The default folder is named **Gateway** under the account's
   **Library → Application Support**. Below, `PRIVATE` denotes that folder's absolute path.
2. Run `make gateway-stage`. The installer reads tracked code from the commit, copies locked packages
   offline into a fresh release and marks it complete last. A complete release can be reused. Never run a
   version from a pending public pull request with credentials.
3. Set `GATEWAY_HOST` privately to the approved gateway subdomain. Run `make gateway-prepare` once.
   It reads an allowlist of the original app's settings via the Azure CLI, excludes credentials and probes,
   and creates an independent certificate pair. The private key stays here. Terraform sees only the public
   certificate, expiry, application name and one table scope. Save the non-secret profile securely for
   rebuilds after Azure retirement. Never copy private keys into a backup or another host.
4. Use the [independent identity root](../../gateway-identity/README.md). Show and review a saved plan
   **before** applying it. After approval and creation, `make gateway-bind` reads the outputs privately.
   The Google plan needs this new object, so review that plan separately. Leave the old caller intact.
   Follow [Mac sign-in](#mac-sign-in) with the owner before installing. No API keys.
5. With permission for the local database, run `make gateway-database` once. It targets only the
   foundations cluster's existing local-course PostgreSQL deployment. If the instance, role or grants
   differ, stop and inspect. Never create a replacement cluster. The login owns only `gateway_traces`,
   has four connections at most and cannot administer the instance. A private socket bridge authenticates
   through the pod's network address. It neither borrows another application's login nor exposes a port.
6. Run `make gateway-install` to initialize local experiments, start the bridge and one worker, and
   check readiness. Installation can warm provider sign-ins. It never changes DNS. Login agents use
   owner-only settings and restart on exit. A worker lock protects in-memory state. Use
   `make gateway-check` for local health, database login and certificate lifetime and
   `make gateway-logs` for recent fixed event names. Four files of 256 KiB bound the log.
   A healthy socket is not proof of a valid provider login or successful trace delivery.

### Mac sign-in

The Mac proves its identity to Microsoft with its certificate. Each provider then exchanges that
proof for short-lived access. Keep the working Azure rules in place. A certificate renewal for the
same identity keeps these rules. A replacement identity needs a fresh review.

1. Compare the issuer (`iss`), tenant (`tid`), audience (`aud`) and subject (`sub`) privately.
   The subject must match the Mac service principal's `object_id` from `gateway-identity`.
   Stop if it differs. Reuse the existing issuers only when the issuer and audience match.
   Require the exact Mac subject and tenant in **both** consoles.
2. In [Claude](https://platform.claude.com/docs/en/manage-claude/workload-identity-federation),
   add a rule for the existing gateway service account. Select only the gateway workspace,
   `workspace:inference` and ten minutes. Check the audience against the bare application ID.
   Remove the default workspace from the new rule if preselected.
3. In [OpenAI](https://developers.openai.com/api/docs/guides/workload-identity-federation),
   add a mapping to the existing gateway project and service account. Clear **Create a new
   service account**. Choose **Restricted**, expand **Model capabilities** and set only
   **Responses** (`/v1/responses`) to **Write**. The parent shows **Mixed**. Leave other
   endpoints at **None**.
4. `make gateway-prepare` copies the Azure rule reference. `make gateway-bind` leaves it in
   place. In the owner's private `profile.json`, set only `env.ANTHROPIC_FEDERATION_RULE_ID`
   to the new Claude rule ID. Keep file mode `600`. OpenAI selects the mapping from the
   matching claims, so its provider and service account references stay the same.
5. Read back the setting and check a sign-in exchange with each provider before using the
   profile. Keep tokens in memory and out of logs. An exchange sends no model prompt.
   If refused, check the subject, tenant, audience and selected rule before retrying. Leave
   clients on Azure. Never broaden permissions to clear a sign-in failure.

### Certificate renewal

For renewal, run `make gateway-renew` with the existing profile. It creates another private pair in a
new directory and adds a second public certificate to the identity input. Plan an addition only.
After separate approval, apply and bind, restart the installed release and test authentication while
both certificates are valid. To revert, run `make gateway-revert-cert` and restart. A check warns by
failing within 30 days of expiry. Check monthly. Remove an old public certificate only under a separate
review after the overlap. The migration guard intentionally refuses deletion.

## C. Independent tunnel, after approval

Use a fresh interactive Cloudflare CLI login. Set `TUNNEL_ORIGIN_CERT` to the path of its temporary,
owner-only management certificate. Never copy that certificate into a job, Terraform or Git.
Run `make gateway-create` once, then `make gateway-connect`. These operate on the new tunnel's own
credential and recorded UUID. Confirm the name and UUID belong to the gateway. Review the private
ingress file with `cloudflared tunnel --config "$PRIVATE/ingress.json" ingress validate`.

Check the authoritative zone for **any** existing record and overlapping Worker routes before the
separate DNS approval. Only then run `make gateway-dns`. It checks common records, refuses uncertain
answers and uses Cloudflare's create-only route command with no overwrite option. Never point an
existing website at this service. Remove only the temporary management certificate after use.
Preserve the tunnel's own JSON for reinstall. The connector is stopped on an upgrade or rollback.
Run `make gateway-connect` after local checks pass, without repeating DNS creation.

The [ingress rules](origin.py) match one hostname and exact paths, with a final 404. The origin
checks method, raw path and host too. Never add a second route to the socket, a same-zone Worker
in front of it, or an address rewrite. Cloudflare documents [how Workers can change the connecting
address](https://developers.cloudflare.com/fundamentals/reference/http-headers/). Reject missing,
duplicate or malformed addresses. Keep the Azure default elsewhere. Responses use
[event streams to avoid buffering](https://developers.cloudflare.com/tunnel/troubleshooting/).
Test actual first-event timing and long answers through the public route. A long silent upstream can
still time out.

## D–G. Proof, clients, overlap and retirement

- Compare issuer, subject and audience against approved identities privately. Report claim names,
  shape and presence of a single-use ID only. Check both Google logins before calling any model.
  Use [Microsoft's certificate assertion rules](https://learn.microsoft.com/en-us/entra/identity-platform/certificate-credentials)
  and preserve the storage resource's trailing slash when appending `/.default`.
  [Anthropic's single-use rule](https://platform.claude.com/docs/en/manage-claude/workload-identity-federation)
  applies to the assertion. Reuse the resulting lab token.
- First check unauthenticated refusal, address spoofing, private endpoints, database grants, a forced
  spending refusal with fakes, recovery after a worker restart and a synthetic trace. Estimate and
  request permission separately before each paid model test. A computer sign-in cannot prove App Attest.
  Verify signed alpha builds for every client, including the secondary game target. Then test beta.
  Reboot only with permission. Login must complete for the agents to start.
- For at least seven days retain both endpoints. Check calls grouped by origin, app and build using
  `make query` and check for missing telemetry against the old endpoint's independent access evidence.
  A quiet trace table alone cannot prove no callers remain. Older installed builds can keep using the
  original host. Challenges are process-specific and request limits are per endpoint. Stay on the same
  host through each sign-in. Both workers share the version-checked spending records.
- **Rollback before retirement** means setting each affected build's host back to its saved Azure
  address, releasing the corrected build and retesting sign-in. Verify this path before beta.
  `make gateway-rollback` only restores the prior local release. It does not update phones.
- Retirement requires a new reviewed plan and approval. Remove only the original container, then its
  environment and log workspace. Keep resource groups, identity foundations, spending tables, traces,
  websites and slide resources. Never destroy either shared gateway stack. Review any removal of old
  provider trust last, including Google. There is no retirement action in this change.

## Backup, rebuild and removal

Stop only this service with `make gateway-stop`. The public address then has no origin. Take a quiet
backup with `make gateway-backup`. The command keeps the dump and artifacts privately and checks a
scratch restore against counts. Save a separately protected copy outside the cluster. A local snapshot
cannot protect against losing the entire Mac. Monitor free disk and backup age. No automatic deletion.

`make gateway-uninstall` removes only the three login jobs, sockets, pointers and staged releases.
It preserves profiles, credentials, database, backups and DNS. Rebuild by staging the approved commit
again, installing, checking and reconnecting. Do not repeat the original provisioning operations.
If the database and role are both lost, recover the existing shared instance first. Restore a trusted
snapshot under the same private root. Preserve any old login file and artifact directory separately.
Use `make gateway-recover SNAPSHOT=<verified-folder-name>` after staging. It refuses an existing
target. Confirm the recovered counts and recheck the combined history before reconnecting. For a lost
Mac, issue a new key on its replacement and review trust again. Never erase the shared PostgreSQL
volume. Full retirement of credentials, DNS or database data needs separate ownership checks and approval.

See the [private billing MCP](billing/README.md), [credit routing](CREDITS.md) and [historical trace queries](../../docs/TRACES.md).
