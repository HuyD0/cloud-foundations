# Disposable GitHub Actions runners on a Mac

The Mac takes selected **private** checks. The default is a fresh Linux virtual machine through
[Apple's container tool](https://github.com/apple/containerization). GitHub assigns it
one job. Then the Mac removes it. The runner image stays cached on disk.

This runs while you are logged in and the Mac is awake. It uses local memory, disk,
internet and electricity. [Self-hosted compute is free](https://docs.github.com/en/billing/concepts/product-billing/github-actions#how-use-of-github-actions-is-measured).
The controller checks GitHub once a minute while idle. It runs one job at a time. After selecting a job it remembers the project in
`last-project` and starts the next search after that project, wrapping around the list.
An empty queue or unavailable project does not take a turn. A failed startup does.
No active job is interrupted. The separate native Mac runners can work at the same time.
The controller itself never deploys. A manual release workflow may publish packages,
change cloud resources or incur costs. Review its target and cost before starting it.

## Which job goes where?

| Job | Machine |
|---|---|
| Daily Drill (`langgraph`), `test.yml` → `notebooks-ship-unsolved` | Disposable Linux ARM64 VM |
| BotLane, `ios-core.yml` → `eval-cases` | Disposable Linux ARM64 VM |
| Other owner-only Linux builds, offline tests and infrastructure checks | Disposable Linux ARM64 VM |
| Authorized cloud steps, including registry maintenance | Manual dispatch, disposable Linux VM |
| Explicitly approved Docker publishers | Manual dispatch, one-job native Mac listener |
| Existing trusted app checks including Xcode and local cluster access | Existing private macOS runners |
| Windows-only checks | Opt-in manual job on a separately registered Windows machine |
| TestFlight | Build and upload directly from the Mac |
| Public infrastructure pull requests | GitHub-hosted Linux |

The existing Mac listeners can run alongside the single disposable runner.
Check free disk space before a large build. Prefer one memory-intensive suite at a time,
especially when the local k3d cluster is also running.

## See it work

Open **Actions** in the private app repository. In a run, choose the job above, then
**Set up job**. A runner named `apple-ci-…` is temporary. Check the job labels to distinguish `apple-vm` from `apple-docker`. A successful job
on the regular Mac runner does not prove that the Linux VM worked.

On the Mac, run these in the shared checkout.

```sh
python3 -B runners/manage.py status
container list --all --label foundations.disposable=true
df -h .
```

Look for a start and retirement with the same name. When idle, the second command should
show no runners. An image or a stopped builder is normal. Check the actual job result in
GitHub Actions. A listener can exit normally even when the tests fail.

## How the parts work together

1. Check the owner, repository visibility, PR author and source repository before
   requesting a runner. Use read-only permissions for checks and disable persisted
   checkout credentials. An owner rerun of somebody else's change is insufficient.
2. The login agent checks up to 50 queued and 50 in-progress runs per repo. It matches
   workflow, job display name, event, actor, rerun actor, repository, run ID, attempt
   and labels against a private local list. It refuses to start a job below 12 GiB free.
3. The Mac requests a [one-job registration](https://docs.github.com/en/rest/actions/self-hosted-runners#create-configuration-for-a-just-in-time-runner-for-a-repository)
   using the signed-in GitHub CLI. It passes the temporary configuration through standard
   input. The host's GitHub token stays on the Mac. The controller stores the VM name
   and repo locally so it can recover after interruption.
4. The VM has two virtual CPUs and 5 GiB of RAM. [Its startup script](image/entry.sh)
   applies a firewall, then switches to a non-root user, clears Linux capabilities and
   blocks gaining privileges. It permits loopback, replies, DNS to the assigned resolver
   and public IPv4 HTTPS. It drops unsolicited inbound connections and blocks private
   IPv4 destinations. No host directories, SSH agent, Docker socket or host ports are shared.
5. The listener takes one job. The VM is removed on exit, with a 100-minute outer timeout for longer manual jobs.
   The controller also removes a leftover registration by its own random name. If the Mac
   stops abruptly, the next run retries cleanup before serving another job.

**Trust boundary.** Public HTTPS is available, so a malicious step could still send out
whatever the workflow gives it. Keep secrets out of tests. Grant a release only its required permissions and prefer short-lived credentials. Keep the Mac runners private.
Protect workflow changes. The Mac controller has runner administration rights through
`gh`. Only install reviewed code. Existing native macOS jobs run with your Mac account's
access. [GitHub's security guidance](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners)
also applies to them.

## Install or rebuild

Use an Apple silicon Mac with macOS 26 or newer, Homebrew in `/opt/homebrew`, and the
owner's GitHub CLI login with administration access to the private repositories. Review
[the image](image/Dockerfile), [controller](runner.py) and [installer](manage.py) first.
Run from the repository root with no active runner. The builder can be stopped once
the image is ready. Leave it alone if another project is using it.

```sh
brew install container gh python
gh auth status
container system start --enable-kernel-install
container build --cpus 3 --memory 4G --tag foundations-runner:2.339.1-tools1 runners/image
container builder stop

owner=$(gh api user --jq .login)
python3 -B runners/manage.py install \
  "$owner/langgraph:test.yml:notebooks-ship-unsolved" \
  "$owner/botlane:ios-core.yml:eval-cases"
python3 -B runners/manage.py status
```

The installer checks the repositories, tests the guest and saves a copy of the controller
and the built image ID in `~/Library/Application Support/foundations-runners/`. It writes a
login agent called `local.foundations.apple-runner`. Changing branches no longer changes
the background program. Reinstall to pick up a code or image change. The latest 100
lifecycle messages stay in the private `history` file. The job logs remain in GitHub Actions.

Enable routing only after the controller is ready and the app workflows support it.

```sh
gh variable set APPLE_VM --body true --repo "$owner/langgraph"
gh variable set APPLE_VM --body true --repo "$owner/botlane"
```

The private workflow files own their triggers and job permissions. Keep installation,
routing logic and operating instructions here. This service uses no Terraform state.
Azure, Entra, Key Vault, Google Cloud and Databricks keep their existing deployment paths.
The two example checks and the controller need no cloud sign-in or Kubernetes credentials.

## Add and maintain private routes

The installer replaces the entire list. Edit a private copy of
`~/Library/Application Support/foundations-runners/targets.json` outside Git.
It contains a JSON list of strings. Keep a private backup alongside the reviewed
controller revision. Keep the original two entries if those checks are still active.

For example, a workflow named `checks.yml` with job IDs `unit` and `lint` could have:

```json
[
  "owner/private:checks.yml:unit=Unit tests",
  "owner/private:checks.yml:lint"
]
```

Each job requests exactly three labels. For the first entry above use

```yaml
if: >-
  github.event.repository.private && github.actor == github.repository_owner &&
  github.triggering_actor == github.actor &&
  (github.event_name != 'pull_request' ||
  (github.event.pull_request.user.login == github.repository_owner &&
  github.event.pull_request.head.repo.full_name == github.repository))
runs-on: [self-hosted, apple-vm, "apple-job-${{ github.run_id }}-${{ github.run_attempt }}-unit"]
```

Use the exact display name after `=` when it differs from the job ID. List each
expanded matrix name separately. For a single approved Linux entry in a workflow,
omit the job ID suffix from the third label. When adding another job update both
labels. Keep cloud, model, deletion and publishing steps behind an additional
`workflow_dispatch` and default-branch check. Keep tests offline.

**Docker Desktop grants access to the Mac.** Use `docker+publish` instead of `publish`
in the target for an explicitly trusted publisher. It uses `apple-docker` and always
includes the job ID suffix. The controller only starts it for an owner dispatch
at the current default branch tip. The runner copies only `bin` and `externals`
from a trusted Mac runner, gets a fresh home and talks to Docker Desktop.
It has the Mac user's permissions. This is unsuitable for PRs or untrusted code.
Restrict repository write access and review every action before dispatching.

After reviewing the complete list, wait for any running job to finish and reinstall.
For Docker builds set `MAC_RUNNER` to an existing trusted runner installation.
Omit the `--mac-tools` option for a VM-only list.

```sh
state="$HOME/Library/Application Support/foundations-runners"
python3 -B runners/manage.py --targets-file "$state/targets.json" --mac-tools "$MAC_RUNNER" install
python3 -B runners/manage.py status
```

After installation, run a harmless check. Check the assigned labels, one-time
runner name and retirement. Review every new private workflow for hosted labels,
including fallback expressions and reusable workflows. Old branches and historical
reruns retain their workflow definitions. Update them from the default branch first.

## If a job waits or fails

- **Queued.** Wake the Mac, check `gh auth status`, check disk space and run the status
  commands above. Allow a minute after the previous VM exits. Check for the exact workflow,
  job name and labels. If a run has fallen outside the 50 most recent active runs, rerun it after
  clearing the backlog. No paid runner takes over automatically.
- **VM fails to start.** Run `python3 -I runners/runner.py test`. It checks the guest user,
  privileges, connectivity and runner version without registering. If a registration was
  interrupted, the controller will retry cleanup automatically. For manual recovery run
  `python3 -I runners/runner.py cleanup`. It respects the same single-job lock.
- **Pause new VM jobs only.** With the current controller installed, run
  `touch "$HOME/Library/Application Support/foundations-runners/vm-paused"`.
  A job already starting or running can finish. New VM jobs wait on GitHub. Native
  Mac checks and approved manual Docker jobs remain available. The flag survives
  restarts and controller upgrades. Remove just that file to resume on the next
  poll. The installer still tests its image, so avoid reinstalling while the Mac is busy.
- **Stop the whole controller or roll back.** For the two example apps, set `APPLE_VM` to `false` first. Other VM-only jobs will wait while paused. Let the
  running VM finish, then run `python3 -B runners/manage.py stop`. Cancel and rerun any
  queued jobs after restoring the reviewed image, full target list and controller.
  Keep `CHECKS_ON_MAC` enabled in Daily Drill.
- **Upgrade.** Review [GitHub runner releases](https://github.com/actions/runner/releases).
  Update the pinned Linux ARM64 image digest, version tag in the controller and build
  command together. Rebuild, test, reinstall, then check a private run and its retirement.
  Run `make check` for offline routing and cleanup tests. It creates no runners.
