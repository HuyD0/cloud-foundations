# Family Hub storage

The Mac still serves the shopping page, sign-in, tools and price importer. This optional
stack moves the saved data to Azure. Provisioning and testing leave the current store
selected. The public address, Google sign-in, Cloudflare Tunnel, AI gateway and course
database do not change. If the Mac sleeps the service stops answering.

## What you pay for

One standard storage account keeps locally redundant copies in the configured Azure
region. Budget for the amount stored, table operations, chargeable data leaving Azure
and tiny Terraform state operations. There is no database server reservation or new
scheduled cloud job. Even a read such as opening a saved list or checking a session
uses storage requests. The existing Mac price importer can add requests when it runs.
Estimate costs again before enabling it. See [Table pricing](https://azure.microsoft.com/pricing/details/storage/tables/).

## Why two sign-ins

One app can work with rows in the shopping table. The other can work with sign-in
rows, including session fingerprints. Neither has permission to administer a table
or use storage account keys. Their private certificates stay on the Mac. Keep the Mac
secure because the origin uses both. Restrict its private directory and encrypted
backups to the owner. The household allowlist and Google client settings stay local.

The service stores a small group of compressed pages for each collection. A revision
and checksum protect each store. A change uses [one transaction in one partition](https://learn.microsoft.com/rest/api/storageservices/performing-entity-group-transactions).
If someone saves first, a stale version fails. Refresh and check the list before
trying again. A dropped connection can mean a save succeeded even without a reply.
Never automatically repeat it. Shopping and sign-in changes are separate transactions.

This approach targets a single small household. Each operation reads its role's
snapshot and runs the existing rules in memory. The cap per role is 40 pages of
48 KiB each including partial pages. Each uncompressed collection is capped at
16 MiB. An oversized edition fails before a save. Reduce old offers or design a
larger store before increasing these limits. Never silently discard old entries.

## First setup

Run commands at this repository's root on the operator Mac. Use the private app
checkout for FAMILY_HUB_SOURCE. Install its locked Python 3.12 environment with
make setup and run make check there first. No private files belong in Git.

1. Run `make check WHAT=family-tables` and `python3 -B tests/family-hub-test.py`.
   In the app checkout run `.venv/bin/python -B -m tests.table_emulator` with the
   pinned local Azurite image. Use the shared Mac job guard for heavy checks.
2. With owner approval run `make family-tables-keys` once. The owner-only application
   directory holds the two private PEM files and a separate public certificate input.
   Keep the private files out of Terraform, logs, version control and shell arguments.
3. Use the existing Azure CLI sign-in. Run `make family-tables-plan` and review
   the summary. Only the 13 initial additions are accepted. The separate state key is
   family-tables.tfstate. Bulk deploy and destroy skip this stack. A new account,
   group and two tables have deletion guards. Existing resources require recovery
   or review instead of a second setup.
4. After specific approval, `make family-tables-apply` checks the saved plan and
   applies it once. On interruption inspect the isolated state before doing anything
   else. Use `make family-tables-configure` to recover the local client settings
   after a confirmed successful apply. It refuses to overwrite different settings.
5. Allow access grants to propagate. With approval run `make family-hub-tables-probe`.
   It checks that each identity can read only its own table and creates, changes,
   reads and deletes fictional rows under a unique test partition. It verifies
   stale writes fail and the test rows are gone. A failure warrants investigation.
   Never grant a wider role to get past a denied request.

## Switch only with separate approval

A switch sends the existing household and session records to the configured region.
It briefly pauses the web origin, connector and existing price job. Confirm ongoing
storage use and the price job with the owner. Close independent importers and
companion commands first. Use only the approved app revision for every writer.

1. Check the current site and test a private backup. Confirm the destination
   household partitions are empty and both sign-ins work. Keep the previous
   PostgreSQL setup, restricted credentials and current release available.
2. Run `make family-hub-tables-switch` with FAMILY_HUB_SOURCE pointing to the
   committed release. It probes both roles, pauses writers, restores a PostgreSQL
   dump in isolation, checks each row through both stores and records a private
   snapshot. It refuses to overwrite existing household data, including a partial
   previous attempt. It disables the old bridge, switches the private selector and
   tests the pinned origin and snapshot again before reopening the same tunnel.
   It reinstalls the price job only if already enabled.
3. Run `make family-hub-check`. Try a real approved login, list read, reversible
   edit, second-device read, sign-out and revoked grant. Check an existing deal
   and both price import outcomes. Check again after restart. Take a private
   backup. Keep PostgreSQL until all dependent services have passed their own
   recovery checks and removal has separate approval.

## Recovery and renewal

Before reopening, a failed migration attempts to restore the original agents and
PostgreSQL selection. If the Mac lost power, keep writers closed and verify which
store was active. Inspect the private rollback folder under backups. Never use a
partial destination. After reopening, older snapshots can lose changes or revive
revoked sessions. Pause writers and reconcile changes including revocations before
any reversal. Prefer a previous compatible app version on the current store.

With Azure selected, `make family-hub-backup` checks a private JSON snapshot by
restoring the model in memory. Keep a second encrypted copy off the Mac.
Test disaster recovery in a separately authorized, empty pair of tables via the
app's table_admin restore-empty command, then compare the entire snapshot.
Do not overwrite a running store. Terraform can restore infrastructure definitions.
It cannot recreate lists, grants or private keys.

The local certificates last a year. Check expiration at least monthly. Renew at
least 30 days early. Issue a new pair privately and add distinct public entries
under new map keys for the same roles. Keep both old entries. Review a separate
Terraform plan adding just the new certificates. The initial setup command
deliberately rejects maintenance plans. Probe with the new keys, restart all
clients and verify before reviewing removal of the old entries. Keep account and
table names stable. See [the Mac service guide](../local/family-hub/README.md).
