# Try one Python check in an Azure container

The Mac remains the default. On reviewed private main, one owner-requested worker
runs static security scans, notebook checks and the Python suite in order. The
application checks private terms locally before launch. A failed or missing check
blocks the job. Keep the application's regular Mac workflow enabled. Ordinary pull requests, merges, scheduled runs, Apple builds, Docker image
checks and releases keep their existing routes. A manual result cannot satisfy a
required push or pull request check.

## Try it offline

From the shared repository with the [usual setup](../README.md), run
`make check WHAT=ci-jobs`. Terraform uses a simulated Azure provider. The Python tests
use stand-ins for Azure, GitHub and the clock. Look for passing policy and dispatcher
tests. This command does not register a worker or start anything in Azure.

## Cost and eligibility

One single-use [Container Apps job](https://learn.microsoft.com/en-us/azure/container-apps/jobs)
gets two CPUs and 4 GiB for at most 15 minutes. There are no automatic retries,
scheduled runs, dedicated nodes or always-on replicas. No private network, paid
registry or log workspace is provisioned. The worker pulls the public Linux x64
GitHub runner by digest. It has no Azure identity, Docker socket or app credentials.
A hard stop can lose the unfinished step log. Restrict Azure job start and edit access to the
trusted operator. Never give a GitHub workflow direct rights to this job.

The [monthly subscription grant](https://learn.microsoft.com/en-us/azure/container-apps/billing)
is shared with every other app. Divide remaining CPU-seconds by 120 and remaining
GiB-seconds by 240, take the smaller whole number and subtract other pending usage
and the reserve for web traffic. The theoretical maximum is 1,500 minutes. A full run
reserves 1,800 CPU-seconds and 3,600 GiB-seconds. Include startup and package
installation when comparing with local times.

The launcher reserves 15 minutes per attempt, up to 750 minutes per UTC month
on this Mac. One failed attempt still counts. Only use one trusted Mac and one
operator. The ledger and a time limit cannot enforce a subscription spending cap.
Other apps, direct Azure starts, delayed metering, storage and network charges
can still consume budget. If the remaining balance is unknown or any charge is
unacceptable, keep the Mac route. An invoice showing zero does not measure free
usage. See the [cost rules](../docs/COSTS.md).

## After separate approval

1. From a reviewed checkout on the trusted Mac, verify the Azure CLI account,
   subscription, owner and deployment location. Use the existing private `tfstate-apps` Terraform
   backend. Put `allow_manual_runner = true` in the ignored `ci-jobs/terraform.tfvars`.
   Run `make plan WHAT=ci-jobs`. Expect a dedicated resource group, an isolated
   Consumption environment and a manual job. Review the pinned image, startup
   command and trigger. With provisioning approval, use `make deploy WHAT=ci-jobs`.
   Neither a bulk deployment nor a GitHub deployment includes this stack.
2. First merge the reviewed application workflow through its normal checks. With
   approval for a trial, the owner selects **Actions → Container pilot → Run workflow**
   on main. Confirm that the reviewed `pilot.yml` has one **container** job with
   blocking security and notebook steps before dependency installation. Record the
   run ID and exact main SHA. Earlier workflows with a separate scan are incompatible.
3. With `gh` signed in to that private repository and Azure CLI signed in on the
   Mac, substitute the three actual values. This command only checks GitHub.

   ```sh
   LABEL=$(python3 -IB ci-jobs/dispatch.py "$REPO" "$RUN_ID" "$SHA" --label-only)
   ```

4. Only after checking the shared allowance, other workloads and authorization
   for this exact execution, set `APP` to the trusted clean checkout at that SHA.
   Use the application guide to prepare its locked local environment. The local
   check must pass for this repository, commit and attempt. Pipe its short result
   directly to the launcher. Never construct or reuse a result by hand.

   ```sh
   set -o pipefail
   "$APP/.venv/bin/python" -IB "$APP/scripts/pilot_privacy.py" "$REPO" "$SHA" "$LABEL" |
     python3 -IB ci-jobs/dispatch.py "$REPO" "$RUN_ID" "$SHA" --remaining-minutes "$AVAILABLE" --approve-one
   ```

   A missing private list, changed main, unexpected job or bad result stops the
   launch. The trusted operator controls both processes. The pipe prevents stale
   input mistakes and does not authenticate an untrusted caller. The worker
   receives neither the list nor the result file. If blocked, cancel this manual
   request and keep normal checks running.

The launcher matches the configured owner, private repository, current main,
workflow path, single job and run-attempt label. It checks the worker against
the expected template, reserves time and creates a GitHub just-in-time runner
registration. Only this registration reaches the job through its temporary secret.
Keep CLI debugging off. Do not plan or apply Terraform during a run. Do not send
the registration through Terraform, copy it into logs or share a CLI dump.

## Check and recover

- The final result is **container** in GitHub. A successful container exit alone proves
  nothing about the tests. Compare the same main SHA with a Mac run, including
  collection, skips, failures, queue time, setup, peak memory and execution time.
  Keep required Mac checks and the private denylist in place during the pilot.
  Compare the CPU quota and throttling reported inside Linux with Azure's
  requested resources and sampled usage. Size the reservation from the configured
  resources even if a metric looks smaller. Leave time for the test command to
  fail and upload its last progress before the infrastructure timeout.
- If the run cannot start, cancel that manual workflow and use the normal Mac
  workflow. Keep the original attempt and its reservation. Do not retry blindly.
- The launcher resets the secret to `disabled` and checks that the reset took effect.
  If Azure reports a failed or stopped worker, it can cancel only the matching
  manual attempt with the expected revision, label and one remaining test job.
  GitHub can take several minutes to notice a disconnect. The launcher waits
  for deregistration or removes its own offline, idle worker and confirms removal.
  A cleanup warning leaves the original failure visible. If the worker is still
  busy, leave it alone and check the run and runner again after GitHub updates.
  After a crash, timeout or uncertain response, check **Executions** in Azure and
  **Settings → Actions → Runners** in the private repo. Reconcile the precise
  execution and registration before another start. When the execution has ended,
  ensure the job's `jit` secret is reset to `disabled` and remove only its stale
  one-use registration. The private ledger lives under
  `~/Library/Application Support/foundations-runners/azure/`. Preserve it.
- To roll back routing, leave the option unchecked. No running worker is required.
  Review a separate retirement plan with the owner before removing cloud resources.
  Keep private settings, state and billing records outside public changes.
