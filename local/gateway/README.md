# Move a gateway without moving its clients twice

**Local installation and public access are separate.** The cloud gateway serves existing clients
until their builds change. Installing the Mac worker alone leaves their addresses unchanged.
There is no default site, identity, credit balance, tunnel ID or cluster credential in this repository.
Use this guide from a full, reviewed checkout. Keep the private folder outside Git and cloud sync.

**Already running with its own tunnel?** Start with `make gateway-review` from the passing
main checkout. It prepares the files privately and leaves the worker running. Follow
[Mac gateway delivery](DELIVERY.md) to switch with free checks or request specific paid
tests before the switch. The individual install and rollback commands below are for setup or
maintenance. They require an explicit reconnect and do not perform those delivery checks.

## What runs where

| Part | This host | Enterprise |
|---|---|---|
| Phone API | One Python 3.12 worker on a private Unix socket | The existing container and API |
| Caller address | One Cloudflare address, only behind the dedicated connector | Existing Azure forwarding rules |
| Service identity | Entra application with a local certificate | Managed identity |
| Records and budgets | Same Azure spending table as the cloud service | Same storage interface |
| Traces | MLflow in the worker with an isolated PostgreSQL database | Existing Databricks MLflow writer |
| Process management | Two login agents for the database bridge and worker, plus a third after tunnel connection | The hosting platform |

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

Computer tests carry the tag `app=tester` in the linked app's experiment. The expiry preview
skips them, so they can remain past the app's retention window.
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

Run `make check`. The tests use simulated providers. The [trace tests](../../tests/traces-test.py)
use a temporary home folder to check reports with and without a local installation. Leave the real
gateway and its settings in place. For the extra database rehearsal, cache the exact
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
   A healthy socket checks local availability. Verify provider sign-in and trace delivery separately.

After a restart, sign in to the Mac and check Docker and the local cluster first. Run
`make gateway-check` again. If the database is unavailable, restore connectivity to the
existing instance before troubleshooting MLflow. Do not repeat `make gateway-database`.
The worker can answer even when a trace write fails. Look for `trace_failed` in
`make gateway-logs` and follow the [missing trace checks](../../services/ai-gateway/docs/LOGS.md#an-answer-arrived-but-its-trace-is-missing).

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

## Change the models

The models a person can pick in BotLane, and the one that answers until they do, are in
[`models.auto.tfvars`](../../ai-gateway/models.auto.tfvars). To use a reviewed change on the Mac:

1. Merge the change, update the checkout and run `make gateway-stage`. The choices are copied from that commit into
   the new release. Nothing changes for the phones yet, and no model is asked.
2. **With installation approval**, run `make gateway-install`, then `make gateway-connect` and `make gateway-check`.
   The install first checks that the release could start with these models and the saved settings. If not, it stops
   there and the running gateway stays. Models in Foundry can't be offered here yet, as the Mac has no settings for them.
   The first release with `GET /models` also adds that address to the tunnel, which `gateway-connect` writes. Use these
   steps for it rather than `make gateway-deliver`, which refuses a changed tunnel.
3. Open Settings › AI & Models › Model on a phone. The list should show. That is free.

To go back, run `make gateway-rollback`, then `make gateway-connect` from the earlier checkout. Each release keeps its
own models. A release from before the setting ignores what people picked: BotLane notices that another model
answered, says so and doesn't use the answer, but the request was sent and paid for. Until the gateway is updated
again, choose **Cheapest available** in BotLane.

## Check one provider from a computer

**Off by default.** Use this when a phone normally asks one provider and you need to check
another. No phone setting, DNS record, tunnel, provider grant or Azure deployment needs to
change. A computer check still leaves App Attest to verify on a signed phone build.

If tester choices are already installed, go straight to step 5 to test the **running**
version once. For a **candidate** use [delivery with optional tests](DELIVERY.md#from-merge-to-live-traffic).
Configuring a choice never schedules a call.

1. From the repository root run `make check WHAT=services/ai-gateway` for a free rehearsal
   with simulated sign-in, providers and spending. Look for `check: all passed`.
2. Start with a working installation with [computer sign-in](../../services/ai-gateway/docs/GATEWAY.md#calling-it-from-a-computer)
   and local tracing. Stage a reviewed commit with `make gateway-stage`. Review the
   [example](tester-models.example.json). Keep only the approved names and priced models.
   Save the selection as `tester-models.json` in the private gateway folder with mode 600
   (only the owner can read or write it). Leave credentials and phone settings alone.
3. Run `make gateway-tester-check`. It reads the staged settings offline. With both examples
   selected it prints `Valid tester choices: test-gemini, test-openai`. This checks configuration
   only. It cannot prove provider access, an available credit balance or a live reply.
4. **With installation approval**, run `make gateway-install`, then `make gateway-check`.
   The installer repeats the settings check before stopping the worker. Installation interrupts
   requests and stops the connector. If it was connected, restore that same connector with
   `make gateway-connect` and check again. Keep the existing DNS record.
5. **A real message may cost money.** Run `make gateway-tester-send` in a terminal to see
   each installed choice and the amount the gateway would set aside. Press Return to cancel
   for free. Obtain separate approval for each paid call. Enter just one displayed name,
   for example `test-gemini`, to send one fixed request through the public gateway.
   The command uses your existing [Azure CLI sign-in](https://learn.microsoft.com/en-us/cli/azure/account#az-account-get-access-token).
   Never copy a token. The helper prints whether the answer streamed to completion and
   withholds the text. Check the [local trace](../../services/ai-gateway/docs/GATEWAY.md#test-one-provider)
   for the chosen provider, result and cost. A failure after sending can still cost money.
   Do not repeat the call until you have checked the record and obtained fresh approval.

If validation fails, check file permissions, model spelling, provider settings and the linked
app's trace experiment. A changed app list needs a normal installation with the test file set
aside first. Changes to the file take effect when the worker starts. If the command and
worker disagree on the selected model the worker rejects the request before spending.
To disable these choices, move the file out of the gateway folder to a private
location and repeat the approved install and reconnect steps. Do this before rolling back to
a release without the check. The original tester access to one app stays as configured.

## C. Independent tunnel, after approval

### When to share a tunnel

[Cloudflare can route several hostnames through one tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/configuration-file/).
A tunnel carries traffic from Cloudflare to a connector, a program called `cloudflared` running on
the host. The website address (hostname) and path tell the connector which service should answer.
For example, one connector can route `docs.example.com` and `status.example.com` to different
ports. A final catch-all rule returns 404 for everything else.

Share a tunnel when the services have the same operators, access needs and maintenance window.
If the last connector stops, all addresses using that tunnel lose their route. Choose separate
tunnels when credentials, recovery or shutdown need to be independent.

**Use one dedicated gateway tunnel for all its clients.** A phone app and a game both
call the same API at a single hostname such as `gateway.example.com`. Adding a client or model
does not require another tunnel. Keep the course, household and finance connectors separate.
This lets an operator change the gateway credential or restart its connector without touching
those routes. The Mac, its power and its internet connection are still shared points of failure.

Only the [listed API routes](origin.py) reach the worker's private socket. For example,
`GET /healthz` returns 204 with an empty response. A request to `/probe/identity` returns 404.
Keep PostgreSQL, MLflow, the identity helper and administrative tools private. The gateway
still checks caller identity and spending limits for model requests. A tunnel alone cannot do that.

### Check before creating anything

1. Run `make gateway-check` for the worker and database. It also checks a loaded connector.
   This can pass before a tunnel exists.
2. Open **Tunnels** in the Cloudflare account or run `cloudflared tunnel list` with existing
   management access. Match the name and ID privately against `tunnel-id` and `tunnel.json` in
   the gateway folder. A missing local file or a different running connector cannot establish
   whether a gateway tunnel exists in the account.
3. If the tunnel already exists, verify its own credential and reuse the connection step.
   If the ID differs or the credential is missing, stop and recover the correct one. Never
   borrow a different service's credential. Create only if the account has no gateway tunnel.
4. Check connector health, hostname routing and DNS separately. A connected tunnel can still
   return 404 for all requests. Keep the existing cloud address working during these checks.

### Connect and publish in separate steps

For creation and DNS changes, use a fresh interactive Cloudflare CLI login. Set
`TUNNEL_ORIGIN_CERT` to the path of its temporary, owner-only management certificate.
Never copy that certificate into a job, Terraform or Git.

For a **new** gateway tunnel only, run `make gateway-create` once. For a new or existing
tunnel, confirm its name and unique ID belong to the gateway, then run `make gateway-connect`
with the saved tunnel credential. This starts the connector and leaves DNS unchanged.
Check the private routing file with `cloudflared tunnel --config "$PRIVATE/ingress.json" ingress validate`.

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

## Share a phone app's budget with Alpha

Alpha is the owner's separate TestFlight copy. Apple gives it a different identity.
Registering it as a new spending account would give it another daily allowance. Instead,
give the existing app a second sign-in. If the daily limit is $5 and the regular app
has spent $4, both versions together have $1 left until midnight UTC. The gateway
reserves the most a call could cost before sending it. Install and provider limits
still apply. Both versions use the same allowed models and new-install limit.

1. Verify the production App Attest entitlement and the exact signed application
   identifier in the private Alpha archive. Check the team against the existing app.
   A bundle name alone or a developer session cannot prove identity.
2. With separate permission for access, put `alpha-apps.json` beside the private
   `apps.json` on the Mac. Use owner-only permissions (file 600, folder 700).
   The following example uses a fictional team and app. Keep actual values out of Git.

   ```json
   {"play": "TEAMID1234.com.example.play.dev"}
   ```

3. Use the [reviewed delivery process](DELIVERY.md). The staged check reads this file
   as `GATEWAY_ALPHA_APPS`. Each key must already exist in `GATEWAY_APPS`. A wrong
   team, duplicate, wildcard, unknown name or reused identity stops setup. Leave
   `apps.json`, the normal sign-in, storage rows and MLflow experiments alone.
   The switch needs approval. Live provider tests are optional and each needs its own approval.
4. Test the signed Alpha on a real phone after release. With permission for one paid
   request, check one answer and the matching local trace. MLflow keeps the existing
   app and experiment. The gateway adds `app_channel=alpha` from the verified identity
   for calls and on-device reports. A missing tag alone cannot establish the app version.
   Read traces through the [local query guide](../../docs/COSTS.md).

Without the file, the Mac accepts only its ordinary phone list. To withdraw one Alpha,
remove its mapping through a reviewed configuration change and restart with approval.
Stored Alpha sessions then stop working. The normal app keeps its sessions and spending.
A previous release without this option also refuses Alpha. Reverting the gateway
does not reroute the phone. Use a previous working phone build if needed.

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
  Verify a signed Alpha from current main for every client, including the secondary game target.
  Each app needs owner approval of its exact Alpha build and revision before a separate Beta upload.
  Confirm the uploaded build with Apple and test the actual Beta.
  Reboot only with permission. Login must complete for the agents to start.
- Keep both endpoints during cutover. There is no fixed waiting period. Use `make query` to group
  calls by origin, app and build. Check for missing traces against the old host's access records.
  A quiet trace table alone cannot prove no callers remain. Older installed builds can keep using the
  original host. Challenges are process-specific and request limits are per endpoint. Stay on the same
  host through each sign-in. Both workers share the version-checked spending records. If any app
  still relies on Azure or the evidence is incomplete, keep the old host available.
- **Rollback before retirement** means setting each affected build's host back to its saved Azure
  address, releasing the corrected build and retesting sign-in. Verify this path before beta.
  `make gateway-rollback` only restores the prior local release. It does not update phones.
- Retirement requires a new reviewed Terraform plan and explicit deletion approval.
  Remove only the original container, then its environment and log workspace.
  Keep resource groups, identity foundations, spending tables, traces,
  websites and slide resources. Never destroy either shared gateway stack. Review any removal of old
  provider trust last, including Google. There is no retirement action in this change.

## Backup, rebuild and removal

Stop only this service with `make gateway-stop`. The public address then has no origin. macOS may
still be stopping a login job when the command returns. Check the worker and bridge with
`launchctl list | grep 'local[.]gateway[.]'`. Wait until both disappear. If the backup command says
the worker is running, recheck before retrying. Leave the shared PostgreSQL instance running.
Take a quiet backup with `make gateway-backup`. The command keeps the dump and artifacts privately and checks a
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
