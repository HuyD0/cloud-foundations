# Deliver a gateway update on the Mac

A merge starts [GitHub checks](../../.github/workflows/checks.yml). A trusted Mac can then
pick up the exact passing version, test it privately and reconnect the existing tunnel.
**Normal delivery makes no model requests.** You approve the switch. Choose a paid test
only when you want a real answer. Public GitHub jobs have no access to the Mac.
This is for code updates on an [already connected gateway](README.md). It does not change
phone builds, DNS, Azure hosting, database schemas, access rules or Terraform.

**Plan a quiet window.** Only one worker may accept requests. It keeps short-lived sign-in
challenges and request limits in memory. A second worker could use a different set.
Preparing the files leaves the old worker online. During the switch the site is unavailable.
Allow time for startup and recovery. Optional tests add time for replies and traces.
A phone mid-sign-in may need to start again. A restart resets
in-memory limits. The persistent spending ledger and PostgreSQL records stay in place.

## Try it without spending

Run from the top of a trusted checkout with the [test prerequisites](README.md#a-review-offline).
On a shared Mac use its normal guarded test runner.

```sh
make check WHAT=services/ai-gateway
```

Look for `check: all passed`. The [release tests](../../services/ai-gateway/tests/test_delivery.py)
use fake jobs, providers and private files. They also simulate a failed tunnel and a failed recovery.
Run `make check` for all checks, including the [local reporting fixtures](../../tests/traces-test.py).
No real login, deployment or paid prompt is part of these checks.

For example, change a simulated provider failure into a missing trace in the release test.
The old worker should come back in both cases. Undo that test edit before preparing a real
release. An earlier good answer never satisfies a new test.

## Prepare once

Use a full clone with the trusted GitHub repository as `origin` and the GitHub CLI pointed
at that same repository. The signed-in operator needs read access to main and its Actions
runs, private gateway files, the existing Microsoft tester sign-in and the Mac login jobs.
Keep Git, GitHub CLI, Azure CLI, uv, Python 3.12, the pinned packages and the local
reporting dependencies available on the Mac. No cloud management certificate is needed.

1. Run `make gateway-check`. Keep the existing cluster, database bridge and tunnel running.
   Check the public address and the identity certificate. It must have more than 30 days left.
2. Keep the [tester choices](README.md#check-one-provider-from-a-computer) installed.
   Both delivery modes validate the existing private configuration, including at least
   one valid choice. This offline check sends nothing to a model. A tester file change
   needs a separate approved installation first.
   An optional [signed Alpha identity](README.md#share-a-phone-apps-budget-with-alpha)
   needs separate owner approval before staging. The settings check covers the presence
   and contents of `alpha-apps.json`. Any change during review invalidates approval.
3. Leave the working configuration in place. Handle changes to credentials, tunnel routes,
   app lists, trace experiments and database versions separately. Back up PostgreSQL before
   data changes using [the recovery guide](README.md#backup-rebuild-and-removal).
   This process reuses existing experiment IDs and has no database restore step.

## From merge to live traffic

From the repository root in a Mac terminal, start with `make gateway-review`.
Look for `Review complete`. You can stop there. The candidate stays on disk.
No command below runs in the background. A merge alone cannot charge or deploy.

| Command | When to use it |
|---|---|
| `make gateway-review` | Prepare the exact passing main commit and check the current site. No switch, approvals or model calls. |
| `make gateway-deliver` | Normal release. Repeat the free checks and ask before switching. No model calls. |
| `make gateway-watch` | Wait for one passing gateway change, then offer normal delivery. Checks GitHub every 90 seconds. Ctrl-C ends the wait. |
| `make gateway-deliver-tested` | Request one or more paid tests of the candidate during the switch. |
| `make gateway-tester-send` | Separately [test the installed version](README.md#check-one-provider-from-a-computer) once, without a release or interruption. |

For example, after a change to the phone sign-in list, use normal delivery and check the
signed phone separately. After a model change you might want a paid check before switching.
Use `make gateway-deliver-tested`, choose `test-gemini` or `test-openai` if listed, or type
`all` for every listed choice. A selection only requests a price. Each call still requires
its own approval. Cancelling any prompt stops the whole release.

The [controller](delivery.py) checks the latest main push, workflow, revision, attempt and
successful jobs, including scripts and the gateway suite. A pull request or skipped check
does not qualify. The watcher compares gateway files with the installed version, ignores
documentation-only changes, and asks you to confirm the revision before opening a temporary
checkout. It removes that checkout on exit if clean. It never updates your working branch.
Keep the controller itself in a reviewed checkout.

1. **Stage for free.** Copy the checked code and cached packages into a new private release.
   Check old and new source files against Git, the current jobs, certificate, database,
   reporting and tunnel. The old worker continues serving throughout approval.
2. **Only for requested tests, approve each paid request separately.** Review the exact version, model and maximum
   gateway reservation shown before answering. A quote of US$0.000307 is less than a cent.
   The provider can charge even on an interrupted reply. Ordinary storage usage can also
   cost money. The controller stops for a quote of US$0.01 or more. This is a check on
   the gateway estimate, not a guarantee about a provider invoice or remaining credit.
3. **Approve conditional promotion.** Confirm the displayed version only if a service
   interruption is acceptable now. Pressing Return at any prompt cancels before shutdown
   or spending. All prompts share a 15-minute window. On timeout the command exits,
   releases the maintenance lock and leaves the prepared files in place. Start again
   for fresh approval. An approval applies only to this attempt.
   A new main revision, a CI rerun or changed private settings invalidates the approval.
4. **Verify privately.** The controller saves a private recovery record, disconnects the
   gateway tunnel, waits for the old worker to exit and starts the candidate. It checks
   the database, health and rejection of unsigned requests. Each approved test uses
   the same Microsoft sign-in, private socket, provider, streaming code and spending
   controls as a computer check. Only the fixed short text is sent. No fallback or retry.
5. **For each requested test, verify its receipt.** The [local query](receipt.py) matches the response request ID
   to exactly one successful local MLflow record with the expected tester, feature, model,
   completed stream, token counts, timing and settled usage within the approved estimate.
   Only the read can repeat while a trace arrives. A spending or trace error blocks release.
6. **Reconnect and confirm.** Only after the private checks pass, the same tunnel reconnects.
   Public HTTPS checks require health 204, unsigned status 401, hidden diagnostics and
   unknown paths 404. The controller records the new active version after these pass.
   Look for `Live and checked`. It keeps the prior release on disk.

Free checks cover configuration, database login, local reporting, routing and access control.
They cannot prove that a model answers, spending settles or a new MLflow trace arrives.
Requested tests check those three things on the private candidate. They do not prove
public model streaming, other providers, Apple App Attest or the installed phone build.
Those need separate approval and checks.

## When a check fails

| Symptom | First action |
|---|---|
| Main is pending, dirty, superseded or already running | Leave the current service alone. Review GitHub Actions → checks and the exact revision. |
| Staging or preflight stopped | Check the offline cache, free disk, tester settings, certificate and existing service. Do not delete a release to force another attempt. |
| A normal release has no new test trace | Expected. To check a live reply, request one separate test of the running version. |
| A check failed after stopping traffic | Look for `Previous release restored and checked`. Verify `make gateway-check` and the public address. Review the local trace before considering any new approval. |
| Power loss or `Recovery incomplete` | After login, check the cluster and private settings. In the trusted reviewed checkout run `make gateway-rescue` and confirm the saved prior version. It sends no model requests. |
| Settings changed or rescue cannot verify the old version | Stop. Inspect the private recovery record, the original release, cluster and connector with the operator. Do not erase the record or borrow another tunnel. |

The recovery record is `delivery-pending.json` under the private gateway folder.
It contains release references and a settings fingerprint, with no credentials. A pending
record blocks another delivery or conflicting maintenance. Rescue uses the same lock,
validates the prior source and settings and checks the restored worker and public route.
An abrupt power loss can interrupt recovery. The controller does not resume paid work on login.

Use `make gateway-logs` for bounded event names and the
[offline trace report](../../services/ai-gateway/docs/GATEWAY.md#test-one-provider) for usage.
Keep IDs, file paths, login details, tokens and payloads private. A rollback cannot undo
spending or erase a trace. For an already completed release see the separate
[rollback instructions](README.md). To stop watching, exit the foreground command.
For another hosting platform, keep the tests, approvals and receipt checks and replace
the Mac job and socket operations with that platform's deployment controls.
