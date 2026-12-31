# Daily Drill web Beta on Azure Table Storage

Beta is a private copy for checking a move. The public website keeps its current
address and remains the source of truth. A person who finishes a lesson there
after the copy will have newer progress there. Nothing here routes public traffic
or copies changes back. Do not send learners to the copy or remove the old stores.

The [enterprise handoff](../local/course/ENTERPRISE.md) explains what another
organization can reuse and what needs its own setup.

## What stays separate

* Terraform gives Beta a storage account, five tables and a certificate sign-in
  with row access to just those tables. It has its own resource group and state
  key, `course-beta-tables.tfstate`. Alpha keeps its existing Terraform addresses.
  The two small roots are tested for equivalent controls. Shared keys are off.
* The public database has a read path only in the [copy tool](../local/course/tables/beta_copy.py).
  The Mac operator needs existing read access. The web process receives only the
  new Beta credential. A separate relay restricts its HTTPS destinations.
* Sign-in, course access and administrator privileges are separate decisions.
  Compare the two directory IDs with the original site and the recovery owner.
  Known accounts with no decision and no prior removal get lessons by default.
  The app determines tutor permission separately. A waiting decision stays
  waiting. Removed and unknown accounts cannot get through the Beta proxy.
  Only the two configured administrators can manage people. No AI service is
  enabled here. Names and email addresses never grant access.
* All five collections move together. This includes saved work, app data, events,
  lesson records, the board, summaries and the original People documents.
  Neither the transfer nor the login list rewrites a decision. Unknown record
  owners or an unsupported sign-in policy stop the operation.
* Some documents carry a short list of save receipts. When the network drops a
  reply, the app uses the list to tell whether it already counted a save. The
  transfer and the backup keep the exact list in order. Documents without a
  list stay that way. The receipts contain no lesson history you can replay.

## Check before spending

Use the trusted operator account. Keep all settings, keys, reports and copies on
the protected machine, outside Git. Keep the private files owner-only. Use the
existing [shared site policy](../local/course/home/README.md#prepare-privately)
and the reviewed Beta settings. Do not put identities in shell arguments.

Run `make check` for the public offline tests. Set `COURSE_REPO` to the clean
private app checkout, `COURSE_REVISION` to the full tested app commit and
`COURSE_DIGEST` to the exact image ID including its prefix. Export these variables.
Run `make course-tables-rehearse` with the cached images and packages described
in the [Alpha guide](../course-tables/README.md). It uses fictional accounts,
tests the app's next save with a full receipt list and reconnects. It also
restores a backup in isolation and reads the saved lesson from fresh tables.

There is no reserved compute. [Azure charges for storage and operations](https://azure.microsoft.com/pricing/details/storage/tables/).
The five-second readiness check makes about 518,400 reads per 30 days at
continuous uptime before retries. Count normal use, backup reads, transfers
and state operations too. Ask before each paid run and before starting ongoing
checks. Review remaining disk space, any active Terraform sessions and the
backup count first. Never run two deployments at once.

## Provision and rehearse

1. Run `make course-beta-tables-keys` once. It writes a private key and public
   certificate under the operator's Application Support folder in
   `course-beta-tables`. Only the public part enters Terraform. The certificate
   lasts one year. Review expiry at least a month ahead. Follow the [overlap
   procedure](../course-tables/README.md) with Beta's own state and credential.
2. After cost approval, run `make course-beta-tables-plan`. Review the saved
   plan privately. Require exactly 16 additions, five individual table grants
   and zero changes, replacements or deletions. Get approval before
   `make course-beta-tables-apply`. A partial run needs state inspection.
   `make course-beta-tables-configure` recovers client settings from an existing
   successful deployment. Never use a blanket destroy to start over.
3. After access has propagated, use the approved `make course-beta-tables-probe`.
   It tests two fictional owners, concurrent saves, reconnect and removal of
   the precise test rows. Investigate any leftovers before proceeding.

## Move a private copy

Use the original Alpha commit and full image ID for every step. A phone or guide
change can advance main without changing the website. Before a copy, switch or
reopening, the tools check [both revisions and the website files](../local/course/RELEASES.md#when-main-has-moved).
Alpha and Beta must still match the approved build and the original promotion
records. During reopening, only the recorded switch to the new storage and
sign-in profile can differ. A new website build or a changed receipt stops the
operation. Keep the private copy closed and review recovery before retrying.

1. Follow the [release gate](../local/course/RELEASES.md#promote-the-exact-alpha).
   Test Alpha, obtain approval of the matching commit and image ID and promote
   that exact image to the original Beta. Confirm both have the shared files.
   Keep public DNS on the original service. Never substitute a manually rebuilt
   image or switch from the phone preview.
2. After separate permission for the real data, run
   `make course-beta-tables-copy APPROVED=yes`. It compares two bounded reads of
   the public site, each limited to 100 pages, 10,000 rows and 4 MiB decoded.
   It refuses a nonempty destination. It creates rows without overwriting
   anything, compares every field and saves a compressed snapshot, an immutable
   access list and the homepage settings privately. A partial copy must be
   reviewed. Do not retry blindly, empty the destination or print the files.
3. Pause the web release timer between jobs with
   `python3 -IB local/course/install_release.py pause`. Use a clean checkout of
   published infrastructure main. After permission to pause Beta and start its
   recurring checks, run `make course-beta-tables-move APPROVED=yes`.
   It closes course access, stops the app through Argo CD, backs up and restores
   the old database privately, and stops if it has any rows to reconcile.
   It pins the new sign-in and storage paths together without pruning. The
   original database and disk stay pinned to their recovery version.
4. Leave access closed while the tool verifies the same image, TLS, sign-in
   redirects and the five collections. It saves a fictional step, restarts the
   workload, confirms the step, removes it and restores the backup separately.
   Every row must still match. An error leaves the private journal available.
5. Before admitting any tester, review any newer removals, changes to admin or
   tutor rights and newer saves on the public site. If they differ, keep Beta
   closed and reconcile with a fresh isolated copy. Only after owner confirmation
   run `make course-beta-tables-open APPROVED=yes`. This reopens the private
   route only. Resume the timer with `python3 -IB local/course/install_release.py resume`.
   Run `make course-beta-verify` with approval for its reads. Test actual login
   using an approved private route. Verify both administrators, an existing
   learner's last step and a denied account before considering a DNS decision.

## If something goes wrong

If the copy stops on an unexpected field, leave the source untouched. Only
documents can have a `saves` property. When present it must hold 1 to 50 distinct
lowercase UUIDv4 values without hyphens, separated by single spaces. An extra
property, a bad key or a change to just one receipt between reads stops the
copy. Check the writer and rerun the fictional rehearsal. Never strip fields
or print records to diagnose a mismatch.

The tool reserves a private `snapshot` directory before reading. After a failed
read, confirm the job has ended, no migration has started and the directory
is empty, private and not a link. Only then set that empty directory aside
under a new private name before a separately approved retry. If it contains
anything, stop and review the files and destination privately. Never overwrite
an earlier copy.

While access is still blocked, get permission to run
`make course-beta-tables-undo APPROVED=yes`. It checks the original applications,
their versions and the closed network policy before restoring both old
selections. Keep both databases, all private backups and the journal. A partial
rollback needs inspection before the timer resumes. After opening, automatic
rollback is disabled. Pause writes and reconcile newer records first.

Use the matching controller for every backup. The Tables profile writes a
compressed export of all five collections, including People and save receipts.
The [restore helper](../local/course/tables/restore.py) adds space for receipts
only in the disposable database. It checks every restored value and preserves
the original timestamp format. An older backup can only restore the fields
it recorded. A PostgreSQL dump alone is stale after switching.
Preserve a tested recovery copy in an approved
private location before decommissioning anything. Rebuilding infrastructure
creates empty storage. Recovery also requires the data, the identity mapping
and fresh credentials.

A public migration is a separate project step. Resolve new registrations,
verify sign-in callbacks and account revocations, freeze writes, reconcile the
final data and provide a way back before moving a hostname. Snapshot comparison
alone cannot guarantee a consistent point in time while people keep working.
