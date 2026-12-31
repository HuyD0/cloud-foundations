# Daily Drill web Alpha storage

For Beta, use the [independent Beta stack](../course-beta-tables/README.md). Never share the Alpha account or state.

The public website already uses its own Azure Tables. This separate Terraform stack
is only for Mac web Alpha. It creates one standard locally redundant
account and the same five tables the course knows how to read. Its identity has row
permissions on those tables only. It cannot administer tables. The default Mac site uses
PostgreSQL until a separately reviewed switch. No changes to Beta, learner
permissions, mobile builds, DNS or the public storage account are part of setup.

## What goes where

| Table | Contents |
| --- | --- |
| drilldocs | Progress, approvals and other documents, by owner and path |
| drillevents | Activity with its original time and event ID |
| drilllessons | Lesson catalogue and order |
| drillboard | Leaderboard entries and update times |
| drillsummaries | Weekly notes and their underlying facts |

The application already has a native Azure Tables implementation. Its five tables
and field names are the migration contract. Use the same code as the reviewed image.
The application's ordinary personal transfer command covers one user's documents
and events. A complete move must also preserve the other tables and every owner.

## Rehearse on the Mac

Run from the shared repository root with a trusted private app checkout. Set
`COURSE_REPO` to its directory and `COURSE_REVISION` to the full commit in the
selected Alpha image. Check the running image and its embedded revision before
a test. Only use a reviewed commit because the local tool imports the storage code
from Git. It ignores working tree edits. The public checks need neither input.

1. Run `make check`. For the isolated Terraform tests run
   `make check WHAT=course-tables`. The mock provider makes no Azure changes.
2. Run `make course-tables-rehearse`. This requires cached Python 3.12 packages
   and the exact Azurite image in the rehearsal script. It runs with loopback-only
   networking for the published port. The client checks a save, a conflicting edit,
   a reconnect, two separate fictional learners, all five record types, multiple
   batches and a second import that must be refused. The container is disposable.
3. Before any paid operation, obtain approval. Use an Azure CLI login for the
   subscription in the shared settings. Run `make course-tables-keys` once on the
   operator Mac. The private key, public certificate input, plan and local settings
   stay under the owner's Application Support directory in course-alpha-tables.
   Keep a protected copy outside Git. Terraform receives the public certificate.
4. Use `make course-tables-plan` only for a new stack. The remote state key is
   course-alpha-tables.tfstate. Check for exactly 16 additions, one Alpha identity,
   five assignments scoped to the individual tables and no replacements. The
   stack is outside the shared deployment and teardown commands. With approval
   run `make course-tables-apply` once. If it stops, inspect state before taking
   any recovery action. Use `make course-tables-configure` to recover local client
   settings after a confirmed apply. Never start over with new keys after an error.
5. Allow the permissions to propagate. The approved `make course-tables-probe`
   uses a certificate and the private app's storage client with temporary records.
   It checks an updated step after reconnecting, a second learner's unchanged step
   and stale update refusal. It deletes only rows it created, using their exact
   keys and versions, and checks that they are gone. If cleanup fails, investigate
   the temporary rows privately. Never empty the tables to clear a failed probe.

## Costs and recovery

There is no new compute reservation. Azure bills for stored bytes, transactions
and chargeable transfers. Empty tables use very little storage. Include readiness
checks and automatic backups in any estimate for an active service. See
[Table Storage rates](https://azure.microsoft.com/pricing/details/storage/tables/)
and [table-level role assignments](https://learn.microsoft.com/azure/storage/tables/assign-azure-role-data-access).
Keep keys disabled and use the [certificate environment credential](https://learn.microsoft.com/python/api/azure-identity/azure.identity.environmentcredential).
The certificate lasts one year. Check monthly and rotate at least 30 days early.
Add a second public entry to the certificates map under a new key. Use a separate
reviewed maintenance plan for the overlap, test the new credential, change the
consumer and only then review removing the old credential. The bootstrap helper
intentionally rejects maintenance plans.

## Move the Mac Alpha

**A merge does not move data.** Use only the owner Mac, the pinned course client
and a clean, reviewed checkout of the published infrastructure main. The [operator
tool](../local/course/tables/cutover.py) refuses other cluster contexts, other
namespaces and an unexpected web build. The private operator directory, its
journal, certificates and backups must never be published. Keep a protected
independent copy of backups. The single Mac and locally redundant Azure account
are still individual points of failure.

### What changes

- The [Alpha overlay](../local/course/tables/workload) changes the database
  connection and the readiness check. The image, approval gate and administrators
  remain the same. The sign-in and PostgreSQL applications stay pinned. Both the
  claim and the original database remain in place.
- The Mac creates an immutable secret in Alpha from the dedicated certificate,
  client and tenant settings and the isolated endpoint. Kubernetes administrators
  can read it. The certificate stays on this Mac, including the local cluster.
  Rotate it with overlapping public certificates and a reviewed replacement secret
  before expiry. A change to the Mac file alone cannot rotate the running pods.
- Alpha accepts traffic only from the existing login pod. The course can use
  cluster DNS and a separate internal connection service. This service permits
  HTTPS connections to the exact Alpha storage hostname and Microsoft sign-in.
  It has no certificate and forwards encrypted bytes. The app still verifies TLS.
  The service has public HTTPS egress. Its code and the cluster are trusted.
- A local helper keeps its sign-in token in memory. Each readiness check tests
  anonymous health and reads storage. At one check every five seconds, continuous
  operation uses about 518,400 reads per 30 days plus app use, retries and backups.
  Confirm the region's [current rates](https://azure.microsoft.com/pricing/details/storage/tables/)
  before enabling it. A storage or Internet outage can take Alpha offline.
  No PostgreSQL fallback is allowed because that could split progress across two stores.

### Operator sequence

1. Set and export `COURSE_REPO` and `COURSE_REVISION` as described above. Run
   `make course-tables-inspect` on the original installation. Check the image receipt,
   healthy login, retained volume, backup capacity and lack of an interrupted release.
   Run `make course-tables-rehearse` with the cached images. The rehearsal restores
   both backup formats in disposable PostgreSQL containers without network access.
2. Get approval for transferring real Alpha data, the interruption, copying the
   credential into local Kubernetes, the test and ongoing use. Check the Mac is
   trusted, free of untrusted workloads and has room for recovery. Pause between
   releases using `python3 -IB local/course/install_release.py pause`.
3. Run `make course-tables-move APPROVED=yes` once. The operator blocks traffic,
   stops the original web pod through Argo CD and refuses other database sessions.
   It restores the private PostgreSQL archive into an isolated scratch database
   and compares all five collections with the source. Only then does it copy to
   empty tables. Each batch only creates missing rows. Never replay a partial copy.
4. The tool installs the storage-aware controller files and makes the private
   selection. Argo starts the same web image against the new account with automatic
   pruning disabled. From the app container a fictional progress step is saved,
   an outdated write is refused and the step is checked after a restart. The exact
   test row is removed using its version. The tool restores a fresh Tables backup
   against the archived schema in another isolated server and compares every collection.
   Traffic is still blocked. Review the result and the private verification record.
5. Only with the owner's switch approval run `make course-tables-open APPROVED=yes`.
   This marks the copy active **before** allowing traffic. Check signed-out denial
   and have the owner use the existing private Mac login to confirm progress.
   The automated test exercises the real storage code independently of the browser.
   Use `python3 -IB local/course/install_release.py resume` to restart the verified
   timer with its existing private app rules. No app release or Beta approval is implied.

### If something fails

Keep the timer paused. Inspect the private journal and the current Argo selection.
Never run the move command again, wipe a table or remove a volume to resolve an error.
Before opening, the approved `make course-tables-undo APPROVED=yes` restores the
original image selection, database route and login access after checking the previous
site. It refuses an open site, a different application or a conflicting deployment.
Inspect any retained temporary resources privately before removing them. If failure
occurred before controller installation, use the original reviewed controller to
resume. Keep both stores and any partial copy for diagnosis.

Once the active marker exists, **do not roll back to stale data**. If the last
network update failed, verify the live policy and both copies before admitting
traffic. For a later reversal first freeze all writers, take a fresh Azure
backup and reconcile changes. Use `restore.recover_snapshot` in
[the offline restore helper](../local/course/tables/restore.py) with the compressed
JSON backup and the matching PostgreSQL schema archive. It reconstructs all five
collections in a scratch server and checks every row. The Tables backup keeps
each document's optional save receipts, which protect against counting a
retried save twice. Only the temporary restore database gets an extra column
when a backup contains receipts. Older exports cannot recreate missing receipts.
See [copy and recovery checks](../course-beta-tables/README.md#if-something-goes-wrong)
for the accepted format. Restore to a fresh destination
under a separate reviewed plan before changing any application. Preserve the originals.
The [web release guide](../local/course/RELEASES.md) explains ongoing image backups.
