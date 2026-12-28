# Disposable GitHub Actions runners on a Mac

The Mac takes selected **private** checks. Each gets a fresh Linux virtual machine through
[Apple's container tool](https://github.com/apple/containerization). GitHub assigns it
one job. Then the Mac removes it. The runner image stays cached on disk.

This runs while you are logged in and the Mac is awake. It uses local memory, disk,
internet and electricity. [Self-hosted compute is free](https://docs.github.com/en/billing/concepts/product-billing/github-actions#how-use-of-github-actions-is-measured).
The controller reads GitHub's API once a minute, including when idle. No VM runs between
jobs. There is no webhook, tunnel, DNS change, cloud deployment or model call.

## Which job goes where?

| Job | Machine |
|---|---|
| Daily Drill (`langgraph`), `test.yml` → `notebooks-ship-unsolved` | Disposable Linux ARM64 VM |
| BotLane, `ios-core.yml` → `eval-cases` | Disposable Linux ARM64 VM |
| Swift, Xcode, signing, Docker, the local cluster check and other existing Mac jobs | Existing trusted macOS runners |
| Public infrastructure pull requests | GitHub-hosted Linux |

Only the two jobs above use the new route. Other jobs can run at the same time on macOS.
Check free disk space before a large build. Prefer one memory-intensive suite at a time,
especially when the local k3d cluster is also running.

## See it work

Open **Actions** in the private app repository. In a run, choose the job above, then
**Set up job**. A runner named `apple-ci-…` indicates a disposable VM. A successful job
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

1. The private workflow checks its existing owner rules and the repository variable
   `APPLE_VM`. Daily Drill also needs `CHECKS_ON_MAC=true`. A selected job requests
   `self-hosted`, `apple-vm` and `apple-job-<run id>-<attempt>`. A rerun gets a new label.
2. A per-user macOS login agent checks the 15 latest runs of each named workflow every
   minute when idle. [The controller](runner.py) checks the private repo, workflow, event,
   owner's account, source repo, initiating and rerunning users, job name and labels. It
   skips forks. One lock allows one disposable VM at a time. The Mac needs 12 GiB free
   before the controller registers a runner.
3. The Mac requests a [one-job registration](https://docs.github.com/en/rest/actions/self-hosted-runners#create-configuration-for-a-just-in-time-runner-for-a-repository)
   using the signed-in GitHub CLI. It passes the temporary configuration through standard
   input. The host's GitHub token stays on the Mac. The controller stores the VM name
   and repo locally so it can recover after interruption.
4. The VM has two virtual CPUs and 2 GiB of RAM. [Its startup script](image/entry.sh)
   applies a firewall, then switches to a non-root user, clears Linux capabilities and
   blocks gaining privileges. It permits loopback, replies, DNS to the assigned resolver
   and public IPv4 HTTPS. It drops unsolicited inbound connections and blocks private
   IPv4 destinations. No host directories, SSH agent, Docker socket or host ports are shared.
5. The listener takes one job. The VM is removed on exit, with a 15-minute outer timeout.
   The controller also removes a leftover registration by its own random name. If the Mac
   stops abruptly, the next run retries cleanup before serving another job.

**Trust boundary.** Public HTTPS is available, so a malicious step could still send out
whatever the workflow gives it. Keep repository permissions read-only, checkout credentials
disabled after checkout, and secrets out of these jobs. Keep the Mac runners private.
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
container build --cpus 2 --memory 2G --tag foundations-runner:2.339.1 runners/image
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
Neither this controller nor these two jobs needs cloud sign-in or Kubernetes credentials.

## If a job waits or fails

- **Queued.** Wake the Mac, check `gh auth status`, check disk space and run the status
  commands above. Allow a minute after the previous VM exits. Check for the exact workflow,
  job name and labels. If a run has fallen outside the 15 most recent, rerun it after
  clearing the backlog. No paid runner takes over automatically.
- **VM fails to start.** Run `python3 -I runners/runner.py test`. It checks the guest user,
  privileges, connectivity and runner version without registering. If a registration was
  interrupted, the controller will retry cleanup automatically. For manual recovery run
  `python3 -I runners/runner.py cleanup`. It respects the same single-job lock.
- **Pause or roll back.** Set `APPLE_VM` to `false` in each private repo first. Let the
  running VM finish, then run `python3 -B runners/manage.py stop`. Cancel and rerun any
  queued jobs that already requested VM labels. New runs use the prior routes. Leave
  `CHECKS_ON_MAC` enabled in Daily Drill to avoid a hosted fallback.
- **Upgrade.** Review [GitHub runner releases](https://github.com/actions/runner/releases).
  Update the pinned Linux ARM64 image digest, version tag in the controller and build
  command together. Rebuild, test, reinstall, then check a private run and its retirement.
  Run `make check` for offline routing and cleanup tests. It creates no runners.
