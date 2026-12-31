# Daily Drill web Alpha storage

The public website already uses its own Azure Tables. This separate Terraform stack
is only for the Mac web Alpha rehearsal. It creates one standard locally redundant
account and the same five tables the course knows how to read. Its identity has row
permissions on those tables only. It cannot administer tables. The Mac site still
uses PostgreSQL until a separately reviewed switch. No changes to Beta, learner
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

## Before switching the site

This is a storage rehearsal. It does not switch Argo CD or read the learners' rows.
The current course network policy allows its private PostgreSQL connection. It needs a
restricted path for Entra sign-in and the Alpha storage endpoint. Keep the credential
outside Git and limit it to this workload. The readiness check and release backup
must follow the actual selected store. A working anonymous health page cannot prove
that progress saves.

Freeze all writers and coordinate with the automatic Alpha release job. Take and
restore-test a private source backup. Verify every owner and all five collections
against a fresh empty destination. Use create-only batches. A batch is atomic within
one partition only. A partial import requires investigation before any retry.
Keep the original private volume and login settings. Before reopening, test a
signed-in save, a restart, access denial and a restore from the new backup. After
accepting new writes, reconcile changes before reverting to an older database.
Never grant Alpha access to Beta or public learner data. Keep the shared PostgreSQL
service until its other users have moved and recovery has been verified.
