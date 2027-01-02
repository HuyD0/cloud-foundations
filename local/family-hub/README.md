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
service no longer needs a PostgreSQL bridge. The [move to the shared
database](#move-to-the-shared-database) is ready and practised, and has not been done. A missing selector after the switch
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

## Move to the shared database

This moves the list and the sign-ins from Azure tables to the [shared database](../database/README.md)
on this Mac. **Every step needs the owner's yes**, given as `APPROVED=yes` for that one step.

Know this first:

- **Azure's copy stops being current** the moment the list opens on the Mac. It is not updated and not
  deleted. Keep it at least 90 days. Deleting it later is a separate decision.
- After the move, every current copy is on this Mac: the database and its nightly backups. If the Mac is
  lost, only Azure's older copy is left. An encrypted copy away from this Mac does not exist yet.
- The list is down while the Mac sleeps, as it is today. It now also needs Docker and the cluster running.

### What the two shoppers do first

1. Open the Shopping app on each phone with a connection, and wait until nothing is left to send. Do the
   same in BotLane on a phone that shows the list.
2. Do not sign out. Everyone stays signed in.
3. Stop using the list until the operator says it is open. Then check that the last few items are right.

A change made without a connection stays on the phone and is sent later. It is safer to send it first.

### The steps

Use a clean checkout of the newest `main`. Close other Family Hub programs on this Mac, such as a
development server or the price companion.

| Step | Command | What it does |
|---|---|---|
| 1 | `make database-upgrade APPROVED=yes` | Lets Family Hub's two logins in at the server, and teaches the nightly backup about it. Restarts PostgreSQL once |
| 2 | `make family-hub-check` | Shows that the list is healthy on Azure before anything changes |
| 3 | `make database-family-move APPROVED=yes` | Closes the list, copies, compares, and starts it on the new database. **It stays closed** |
| 4 | `make database-family-open APPROVED=yes` | Lets people in again |
| 5 | `make family-hub-check` | Shows that the public page works |

**Step 3** stops the price check, the tunnel and the website, in that order. It saves a private copy of
Azure and compares it. Then one transaction creates the tables, the rights, every record and the next
item number, and compares all of it. If anything differs, nothing is kept. It checks that neither login
can enter another database, starts the website, tries a save that it takes back, and makes a backup that
was restored and compared. Azure is only read. The list was closed for about 17 seconds in
practice, plus the time until step 4. Reading real Azure is slower than the stand-in used there.

**Step 4** refuses if a record or Azure changed since step 3, or if the backup is over 26 hours old. If it
is cut off, run it again. It says the list is open only after the public address answered too.

The old PostgreSQL settings are renamed to `postgres-course.json` and kept. That copy on the course's
server is out of date, and nothing can select it by accident: the new database has its own socket,
settings and agent. While a move is under way, the install, backup and price commands refuse to run.

### Going back

`make database-family-undo APPROVED=yes` follows one rule: **the store people used last is right.**

- **Before step 4**, Azure is right. Undo starts the list there again and writes nothing to it. Only when
  something did change on the new database, such as an operator signing out a lost phone, does it go back
  as after step 4, so that phone stays out.
- **After step 4**, the shared database is right. Undo closes the list, keeps a private copy of Azure's
  older records, and makes Azure the same: items, purchases, sign-outs and the next item number. It
  compares before it opens. Someone who signed out stays signed out.
- **If it is cut off, run it again.** Once the list was open on Azure again, Azure is never written again.

Some things need a person. Undo then says what it found and changes nothing:

| What it found | What going on means |
|---|---|
| Something saved in Azure after the move | That copy is kept on this Mac. The list goes back over it, and everyone signs in again |
| The list is too big for Azure | Flyer prices stay behind first, then things bought long ago, then sign-ins. What is open, a favourite or has a deal goes back. Everything stays in the copy on this Mac |
| The shared database is lost | Azure's older copy is used. What was saved since the move is missing, and everyone signs in again |

Run it with `AGREED=look` to close the list and get a code. Then run it again with that code. The code fits
only what was described.

**If the database itself is gone**, `make database-family-restore APPROVED=yes` brings back its newest
backup instead. Everyone signs in again, because that copy could also hold a phone that was signed out
later. What was saved after that backup is missing. The list stays closed until step 4. If it is cut off,
run it again: it uses the same backup, and the nightly backup leaves the half restored database alone.

Undo starts the release that ran before the move. If a later release changed the tables, undo stops before
it closes anything, and the way back needs its own plan. So decide before such a release.

Undo leaves the database on the Mac, shut. Another move refuses while it is there.
`make database-family-clear APPROVED=yes` deletes it, unless someone changed it since.

### After the move

`make database-backup APPROVED=yes` makes a backup now. `make family-hub-backup` refuses and says so. The
private copies that a move and an undo make stay in
`~/Library/Application Support/shared-database/family-hub/`. Never put them in Git.

### What the practice run shows, and what it cannot

`make database-family-rehearse HUB_REPO=… HUB_REVISION=…` uses a temporary home folder, made-up shoppers,
a throwaway cluster, the real bridge and Family Hub's own code. Microsoft's stand-in plays Azure, and small
scripts play launchd and Argo CD. It does not test real Azure and its keys, the real launch agents, the
tunnel, a Google sign-in, or a phone.

`make database-family-practise HUB_REPO=… HUB_REVISION=… APPROVED=yes` moves a copy of one real backup there
and back. **It reads household records, so ask the owner first.**

- It takes the newest file that `make family-hub-backup` made, by the time in its name. `BACKUP=…` names
  another. The file must be private and outside every repository.
- Family Hub's own code first checks that the file is whole. The original is only read.
- It prints only counts, pass or fail. A failure tells the step and its kind, never the words of an error.
- The copy is in one private folder in `/private/tmp` and in the throwaway server. Both go after success,
  failure, Control+C or a normal stop. After a forced stop or a power cut they stay, and the next run refuses
  until someone has looked.
- The live list and Azure are never contacted.

`make database-family-practise-test HUB_REPO=… HUB_REVISION=…` tries that command on made-up files.

## The older PostgreSQL copy on the course's server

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
