# Release the course website on this Mac

A passing web build on the single `main` branch can update the existing local Alpha.
Beta stays on the previous image until the owner tests Alpha and approves that exact
commit and image ID. This never moves a public hostname, creates a cluster, changes
access, uploads to TestFlight or sends an image to a registry.

For example, a new lesson merges on Monday. The Mac checks the successful test and
image jobs, loads that tested image and changes only Alpha's Argo CD image selection.
After the owner tries the lesson, Beta can use the same bytes with its own database
and login. A newer main commit invalidates that decision.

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
Actions. Never substitute a PR check, manual workflow or older green revision.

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
   merges, the exact current revision still needs the image job. A large or diverged
   comparison needs a manual review. The controller takes the shared heavy slot
   only for a verified candidate. Alpha joins the shared queue for up to 30 minutes.
   Later jobs using this queue wait behind it. One controller holds its place across
   timer ticks. A timeout or low resources defer the build to a later poll. After admission
   it checks main, the successful CI attempt and the live selection again before import.
   Interactive Beta and recovery still require an immediately available slot.
3. It verifies the local copy against the job receipt and imports it into k3d without
   rebuilding. A conflicting tag is a stop. Standard setup commands cannot replace
   a managed image. Keep older manual scripts and raw cluster edits out of the workflow.
4. The existing health and storage checks run first. A private PostgreSQL dump must
   pass a catalog read. The job checks main again and changes only the image override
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
current main and the current CI attempt again. Promotion never imports or rebuilds
an image. Repeat promotion of an already matching Beta makes no change.

## Recover safely

- While Alpha waits for the shared Mac slot, use **status** to see the last update.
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
