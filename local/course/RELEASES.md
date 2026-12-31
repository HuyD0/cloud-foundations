# Release the course website on this Mac

The [optional Beta Tables profile](../../course-beta-tables/README.md) requires a verified standard Beta promotion first. Later releases keep the paired login, the reviewed Beta Tables path and a separate recovery pin for PostgreSQL.

A passing web build on the single `main` branch can update the existing local Alpha.
Beta stays on the previous image until the owner tests Alpha and approves that exact
commit and image ID. This never moves a public hostname, creates a cluster, changes
access, uploads to TestFlight or sends an image to a registry.

For example, a new lesson merges on Monday. The Mac checks the successful test and
image jobs, loads that tested image and changes only Alpha's Argo CD image selection.
After the owner tries the lesson, Beta can use the same bytes with its own database
and login. If a phone change lands on Tuesday, the Mac can still use Monday's Alpha
after it [verifies that the website stayed the same](#when-main-has-moved).

The [Alpha readiness setting](README.md#if-alpha-briefly-goes-offline-during-a-build)
belongs to the web application in Argo CD. An image update preserves it. A Beta
promotion carries over the image only and keeps Beta's own readiness rule.

## Opting Alpha into Azure Tables

See the [storage switch and recovery guide](../../course-tables/README.md#move-the-mac-alpha).
The optional profile pins the Alpha application separately from its original login
and protected PostgreSQL disk. Only this profile uses an Azure Tables backup
before each image rollout. The controller reads all five collections twice and
refuses a changing snapshot. It also verifies the storage connection from the pod.
The checks and backup use a small number of billable transactions. Confirm approval
for continuing usage before resuming automatic releases. Beta retains its own checks.

An infrastructure switch changes the Alpha selection. A previous image receipt
alone will no longer qualify that image for Beta. Do not edit the receipt. Wait
for a fresh eligible main build and a new owner decision.

## Check before acting

From a terminal on the signed-in Mac, set the folder shortcut for this window.

```sh
WEB="$HOME/Library/Application Support/foundations-web"
python3 -IB "$WEB/release.py" status
python3 -IB "$WEB/release.py" plan
```

**Status** shows the last poll time in UTC and any deployment records. **Plan** reads
GitHub and the live cluster without deploying. A new install can have an existing
healthy Alpha with no recorded handoff. It cannot approve Beta. A missing job,
changing main or missing receipt holds the rollout. Check the main push in GitHub
Actions. Never substitute a PR check, manual workflow or older green result for a
required check. Plan describes Alpha builds. A report of no web changes does
not establish Beta eligibility.

## Install once

Use a trusted Mac with an existing [course](README.md), [local Beta](beta/README.md),
Docker Desktop, k3d, kubectl, Homebrew Python, a signed-in GitHub CLI with read access
to the private main branch and Actions logs, and the shared resource-aware testing
skill. The user account, runners and checked-out release code must be trusted.
The Mac job can control the local cluster. Never install it from an unreviewed branch.

In the shared repository set `APP` to the trusted course repository and `SETTINGS`
to the local foundations folder containing the existing private Beta configuration.
The setup reads the course premerge rules and the shared Mac resource guard. It copies
reviewed scripts to the private folder above and links the original local Beta settings.
No signing key, public address, cloud credential or database is copied into the job.

```sh
APP=/path/to/course
SETTINGS=/path/to/local/foundations
python3 -IB tests/course-release-test.py
python3 -IB local/course/install_release.py install --app "$APP" --settings "$SETTINGS"
python3 -IB local/course/install_release.py check --app "$APP" --settings "$SETTINGS"
```

Installation enables a ten-minute LaunchAgent for the signed-in user. It costs no
additional hosted compute or model calls. It cannot start Docker or a sleeping Mac.
It saves one current status and requests a Mac notification when that status changes.
After changing the controller, premerge rules or resource guard, review and reinstall.
Pause with `python3 -IB local/course/install_release.py pause` between runs. Reinstall
to resume. Pausing leaves the installed release safeguards and data in place.

## What qualifies

1. A private, owner-run main push must pass its required self-hosted jobs, including
   the Mac app image job. The job must verify the tested pod's image ID and full Git
   revision, retain the Docker object by run, attempt and ID, and print one matching
   receipt. An earlier check script cannot provide this. No persistent cluster
   credentials belong in Actions.
2. The [controller](release.py) compares web build inputs with the running version.
   Unrelated changes alone do not restart the site. If work accumulated across
   merges, a new Alpha still needs the image job for the exact current revision.
   A large or diverged comparison needs a manual review. The controller takes the
   shared heavy slot only for a verified candidate. Alpha and approved private
   Beta promotions join the shared queue for up to 30 minutes.
   Later jobs using this queue wait behind it. One controller holds its place across
   timer ticks. A timeout or low resources defer Alpha to a later poll. Beta stops
   and needs a manual retry. Recovery still requires an immediately available slot.
   After admission the controller checks main, the successful CI attempt and the
   live selection again before import or promotion.
3. It verifies the local copy against the job receipt and imports it into k3d without
   rebuilding. A conflicting tag is a stop. Standard setup commands cannot replace
   a managed image. Keep older manual scripts and raw cluster edits out of the workflow.
4. The existing health and storage checks run first. A private PostgreSQL dump must
   pass a catalog read on the standard profile. The Tables profile validates a
   compressed five-collection backup instead. The job checks main again and changes only the image override
   on the target Argo Application, with a version check against concurrent changes.
   The single replica can briefly stop serving during replacement.
5. Success requires Argo to observe the new selection and report Synced and Healthy.
   The live pod must be ready, run the exact imported image ID, and report the same
   embedded commit. The login, internal services, PostgreSQL and anonymous access
   checks must pass. Beta also runs the existing TLS and connector checks.

## Promote the exact Alpha

Ask the owner to test the web Alpha and confirm the exact commit and image ID shown
by status. A merge, timer, phone approval or previously installed app grants no
permission. Only after that decision, use a local interactive terminal and replace both
placeholders with the full values, including the image ID prefix.

```sh
python3 -IB "$WEB/release.py" promote FULL_COMMIT sha256:FULL_IMAGE_ID --owner-approved
```

The flag records the operator's assertion of consent. It cannot authenticate the
owner. The controller compares the running Alpha, its successful rollout record,
current main and the current CI attempt again. Use the original Alpha commit even
if main has advanced. Promotion never imports or rebuilds an image. Repeat promotion
of an already matching Beta makes no change.

### When main has moved

This rule covers owner-approved private web Beta promotions. The separate
[Beta storage procedure](../../course-beta-tables/README.md#move-a-private-copy)
checks the same evidence before copying, switching and opening access. Each
operation still needs its own approval. Automatic Alpha builds and phone releases
keep their existing rules. Review and reinstall the controller before using it.
Merging this code alone leaves the installed Mac job unchanged.

1. The original main push must still pass every required check, including its
   image job. The job number, attempt, image ID, commit and running Alpha must
   match the saved release record. A replacement image needs a new owner test.
2. Current main must descend from the tested commit. The Mac checks the entire
   difference, including both sides of renames. It permits only phone files under
   `ios/`, `releases/drill.json`, Markdown under `docs/`, the root `README.md`,
   `AGENTS.md` and `CLAUDE.md`, Python tests under `tests/`, and the two check
   scripts `scripts/pr_checks.py` and `scripts/test_ci.py`. Unknown paths, empty
   comparisons or 300 or more changed files stop the promotion.
3. The Mac also compares Git's content identifiers for the source, deployment
   files, course packs, bundled skill, workflows and locked dependencies.
   These cover nested files, so an incomplete path report cannot hide a changed
   website in those folders. Review this list whenever the image build changes.
4. Current main must pass its own required self-hosted push checks. A newer
   web image job requires a fresh Alpha. Missing or pending evidence means wait.
5. After queueing and again after the backup, the Mac rechecks the pinned
   revisions, job attempts, running images and Alpha record. If main moves
   during this operation, let its checks finish and retry with the original
   approval only if the same Alpha is still running. A website change needs
   a new build, owner test and approval. Never edit the saved record.

## Shared website releases

The optional [shared homepage](home/README.md) changes both the Beta course and
sign-in paths in Argo. An ordinary installation keeps its existing paths. A phone
preview with test profiles cannot approve this release.

Prepare the [separate sign-in and administrator lists](home/README.md#preserve-both-administrators-and-existing-learners)
before changing paths. The standard image promotion alone keeps owner-only access.

During an approved maintenance window, pause the controller after any current job
finishes. Check there is no pending recovery. Verify the private backup, login settings
and tested Alpha image, including the required private apps. Review the course and
sign-in paths together before updating either. Keep the database on its existing
path and pin all three applications to the same reviewed infrastructure revision.
Reinstall the reviewed controller before using the new paths.

The operator must opt in separately on the Mac. Set `WEB` as above and `REVISION` to
the full 40-character infrastructure commit used for the shared manifests. This
example writes only a private controller setting. It refuses to overwrite an existing
selection. It never deploys the manifests or changes routing.

```sh
python3 -IB - "$WEB" "$REVISION" <<'PYTHON'
import json, os, pathlib, re, sys
folder = pathlib.Path(sys.argv[1])
revision = sys.argv[2]
if not re.fullmatch("[a-f0-9]{40}", revision) or not (folder / "config.json").is_file():
    raise SystemExit("Check the installed web folder and the reviewed infrastructure revision.")
os.umask(0o077)
with (folder / "shared-home.json").open("x") as selection:
    json.dump({"revision": revision}, selection)
PYTHON
```

The selected workload must use `local/course/home/workload`. Its sign-in application
must be healthy and synchronized at `local/course/home/proxy` from that exact repository
and revision. Both applications must have automatic pruning off. The controller
checks the existing shared Beta and the approved Alpha pod for the sign-in adapter,
Shopping files, game entry page, six engine modules, data and icons. A base course
image without these files blocks shared promotion. Use the app repository's
`deploy/app/README.md` to pin a reviewed private package for the main build before
choosing a candidate. This build selection is separate from the shared login setting.

### First use

Before writing the setting above or changing any paths, verify the approved Alpha.
From the trusted infrastructure repository run this read-only check. Use `alpha`
first and repeat with `beta` after an approved promotion to standard Beta.
Both must pass before the shared paths are selected.

```sh
python3 -IB - alpha <<'CHECK'
import runpy, sys
release = runpy.run_path("local/course/release.py")
release["check_node"]()
config = release["read"]("config.json")
ns = {"alpha": release["ALPHA"], "beta": release["BETA"]}[sys.argv[1]]
release["live"](ns, config, require_home=True)
print("The selected image contains the sign-in adapter and required app files.")
CHECK
```

The standard workload template enables automatic pruning. In the reviewed shared
selection explicitly set `spec.syncPolicy.automated.prune` to `false` for the
workload, as it already is for the login. Preserve self-healing, project boundaries,
the image and database. Block promotion if the app files or login are missing.
A file check cannot prove the games load or a real account works. Check each app
after login. The controller still changes only the tested image.

Keep the setting during recovery. Before returning to standard Beta, pause delivery,
resolve any pending operation with the original settings, restore the original
approved pair of paths and archive the setting privately outside the installation.
Recheck sign-in, saved work and the backup before allowing another update.

## Recover safely

- While Alpha or Beta waits for the shared Mac slot, use **status** to see the last update.
  A busy controller already holds its own lock. Let it finish before using **plan** or
  reinstalling. If the wait ends without a rollout, check memory, disk and other jobs.
- If the image is missing, inspect the matching job and Docker context. A new
  successful run needs its own evidence. Never replace a tag to make it pass.
- If verification fails, the controller tries to restore the preceding image and
  verifies it. It retains the failed record and stops automatic retries of that
  candidate. Inspect the cause before authorizing a new check. A failed or interrupted
  deployment leaves a pending record when the result cannot be proven. Check Argo,
  the saved versions and disk identities. After explicit owner approval use
  `python3 -IB "$WEB/release.py" restore --owner-approved` to recover the previous
  selection. A different operator's selection blocks recovery.
- Image recovery does not revert data. Review schema compatibility before merging
  database changes. Follow the [storage recovery guide](README.md) for a separate
  restore drill. Never automate a data restore. The private backups folder stops
  new deliveries once either environment reaches 12 dumps or 2 GiB of existing
  dumps. Review retention and free disk before removing anything. Docker images
  can also accumulate. Keep both running images and rollback copies.
- A stopped Mac, network outage or expired GitHub access leaves the site at its
  last selection. A stale timestamp needs investigation. See
  [how to inspect the running image](README.md#what-argo-cd-owns).
