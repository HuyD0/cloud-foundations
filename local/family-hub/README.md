# Family Hub on the Mac

Cloud Foundations manages the launch agents, the connector, the DNS route and the independent sign-in project. The private sibling application owns the Google sign-in implementation, MCP tools, local importer and data. The connector serves a single origin. This installation does not touch the course tunnel, the development gateway or any production iOS API.

## How it works

Browsers and MCP clients reach one HTTPS hostname through a dedicated named Cloudflare Tunnel. Only the shopping page and its two assets, shopping API, sign-in, sign-out, MCP, OAuth and discovery paths reach an owner-only Unix socket. Browser sessions are independent of MCP. The public home page shows a sign-in button. The shopping endpoint requires a current household session. All other routes return 404. The normal loopback development server stays separate. The origin requires an application access token for all tools, including reads. Sign-in uses Google's OpenID Connect service for email and identity only. A user must also be on the server's household list. The app runs on the Mac while its owner is logged in and the Mac is awake and connected. A sleep or outage interrupts requests. There is no cloud compute or model call in this setup.

## Which store is active

The migrated installation uses Azure Table Storage. Its original PostgreSQL
database remains available for recovery with the bridge stopped. For new
installations, provisioning and fictional tests alone leave the existing store
unchanged. Follow the
[Azure Table Storage guide](../../family-tables/README.md) for the separate stack,
costs, private keys, migration checks and recovery. Only an approved switch changes
the store. With Tables selected, the check and backup commands use Azure and the
service no longer needs a PostgreSQL bridge. A missing selector after the switch
stops the service. Restore the correct private settings before reopening.

## Operator checks

Run these from the Cloud Foundations checkout with the Mac account that owns the installation. The default source is the sibling application under the developer directory. Set `FAMILY_HUB_SOURCE` if the checkout is elsewhere. Use the original persistent checkout for installs and backups.

- `make family-hub-check` checks the selected store, both restricted connections, both application agents, ingress rules, the local socket, the public sign-in page, anonymous shopping denial, the MCP authentication challenge and both discovery documents. Also check a genuine Google login, an unlisted account denial and revocation after changing the identity configuration. A 401 on a direct request to the MCP path is expected. DNS caches can take several minutes after first registration.
- `make family-hub-backup` verifies a private, timestamped snapshot. With Azure selected it checks the saved JSON against the in-memory restoration. With PostgreSQL selected it restores the dump in a randomly named, isolated database, compares table counts and removes only the temporary database. Run it during a quiet interval. A concurrent edit may require a second comparison. Backups are manual and local. Keep an independently protected copy for disaster recovery. Do not commit them.
- `make family-hub-stop` unloads only these agents and removes their login entries. It leaves DNS, credentials, data and released code intact. The public name will have no working origin.
- `make family-hub-install` stages the committed app code and locked runtime dependencies offline and starts two dedicated login agents. It starts the private database bridge only when PostgreSQL is selected. The connector starts only after an anonymous request to the local socket returns an OAuth challenge. Reinstall only a revision compatible with the active store. A PostgreSQL-only release cannot read the Azure tables. Take a backup and check schema compatibility before rolling back.

## First setup or migration to a new Mac

Get the owner's approval for the hostname, exact household members, sign-in project and running login agents before provisioning. Use the existing domain and a dedicated named tunnel. Check for existing resources first. Do not create replacements when restoring an installation. Install a current cloudflared CLI and uv, then run the private app's setup and tests once to prime the local cache.

All files in the following list belong under `~/Library/Application Support/Family Hub` with mode 700 for directories and 600 for files. Use a private encrypted backup for credentials. Keep them out of shell history, Git and deployment logs.

1. In a dedicated **unbilled** Google project for Google Auth Platform, configure a web application in Testing with the two authorized personal accounts. Use the origin's exact HTTPS callback at `/oauth/google/callback`. Supply the web client download as `google.json`. Keep the project handle in the private `project` file. Verify billing stays disabled. This project has no workload or model APIs. Keep it separate from bulk GCP teardown.
2. Place a JSON object in `household.json` with `host` set to the single hostname without a scheme or path, and `members` set to the exact approved addresses. The server checks membership again on every request. For immediate removal use an atomic replacement with the remaining address and remove the former Google tester. To enable browser imports, set the single owner field in importer.json to one exact enrolled address. Removing that file disables new imports. Browser access and connector grants are separate.
3. Follow the [temporary authorization procedure](../course/tunnel/README.md#bootstrap-once) for cloudflared login. Create a **separate** locally managed tunnel using its own name and `--credentials-file` pointing to the private `tunnel.json`. Do not run any course commands. On recovery use the same original tunnel credentials. The short-lived setup directory holds an account management certificate with much broader permissions than a connector.
4. Migrate or restore the private database first. For subsequent code updates, run `make family-hub-install`. Verify the new tunnel has connections and the target hostname is unused before running `make family-hub-route` with `TUNNEL_ORIGIN_CERT` set to the temporary certificate path. This creates a proxied record without an overwrite option. Remove the local setup certificate and setup logs after use, including after a failure. No account certificate is needed by either agent.
5. Check public discovery, anonymous denial and an unknown route. In Gemini web open Connected Apps, select Create custom app, and use the HTTPS hostname with `/mcp`. Each person connects separately. Never share login links or cookies. Revoke a connection from Connected Apps.

## Shared PostgreSQL on the Mac before the switch

The protected app uses the existing local course PostgreSQL instance. Its database has separate shopping and identity logins. The schema stays under operator control. Neither app login can connect to the course database. The course login cannot connect to the household database. Database and cluster administrators retain operator privileges. The services share capacity, disk, maintenance and downtime. Keep an independent household dump before touching the cluster or the underlying volume. The course backup excludes this database.

The login agent binds a Unix socket under the private application directory. It uses the Mac operator's local cluster tools to open a stream to the database pod's network address. The app requires SCRAM authentication. There is no TCP listener on the Mac and no database route through Cloudflare. Keep the local cluster and container runtime running. If the cluster stops, the protected service cannot read or edit lists. There is no automatic fallback. The site only allows a signed-in owner to preview and confirm validated public offers. No chat tool grants import rights.

## One-time migration

1. Confirm authorization to share the local server and verify that the local cluster, course database, role permissions and persistent storage are healthy. Run the application checks first. Keep the private settings outside both repositories.
2. Run `make family-hub-prepare` once. This creates the restricted database, pending settings and private bridge. If the database or pending settings already exist, inspect them before proceeding. Never recreate the cluster to fix a failed migration.
3. Start from the existing installation and commit the tested application. Run `make family-hub-migrate`. It checks the staged runtime, pauses the app and its tunnel, copies both SQLite files for rollback, imports only into empty tables, verifies all rows, sets the sequences and verifies a restored dump. It switches the private configuration and checks local denial before opening the connector.
4. Run `make family-hub-check`, test an authenticated read and keep the rollback directory private. A failed pre-release migration restores the prior agents. Investigate any partially filled destination before a retry. After the new service accepts writes, do not roll back to stale data. Freeze writes, take another dump and reconcile newer edits and grants first.

The application code runs in a pinned private release. The two SQLite snapshots are for rollback. Logs contain route categories and response codes only. The owner must separately approve deployment and any new endpoint.

## Scheduled public price import

After approval and the application checks, run `make family-hub-prices` on the
Mac. It installs one login agent pinned to the running reviewed release. Run it
again after a release change. It needs no tunnel, identity or database changes.
The application checks the time at login, wake and on the hour, and does its
daily work once after 6 AM Toronto time. No model, desktop control or periodic
cloud job is required. The Mac needs a signed-in session. It cannot run while off.

Follow the private application's **Scheduled Mac publisher** guide for the
operator-only input folder and checked file format. Inspect `mac-flyer-run.json`
in the private application directory for the last local result. Test a missing
input, the wrong branch, a partial edition, and two identical passes. An expired
price must disappear even if no new file arrived. Verify a signed-in read plus
denial for a request with no credentials. An app sign-in is never a household invite.

Use `make family-hub-prices-stop` to remove only this timer. It leaves the
household database, private files, connector and shopping service intact.
A full family service stop removes the timer too. Restore the last good origin
job before re-enabling it. Never put a live file, credential or hostname in Git.
