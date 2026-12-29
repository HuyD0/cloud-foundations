# Putting a new version live

To update the gateway **hosted on a Mac**, follow [Mac gateway delivery](../../../local/gateway/DELIVERY.md).
The commands below deploy to **Azure**, including when run from a Mac. The GitHub workflow
and the local Azure deployment command use the same script.

## Deploying from GitHub

1. Merge a change to `services/ai-gateway/service/`.
2. The `ai-gateway` workflow runs the tests. Then it waits.
3. Approve it, on github.com or in the GitHub app. It builds the image, puts it live and checks it, as [below](#what-make-deploy-does).

A run that waits for you holds back the next one. If the gateway's code changed again meanwhile, reject the older run. Approving it does no harm: it sees that it is old, stops, and changes nothing. Then the newer one runs its tests and asks you. To deploy without a merge, start the workflow by hand from the Actions tab. To go back, use `make rollback` on your Mac.

**Set it up once,** in this order, from the top folder:

1. `make bootstrap` makes the workflow's identity and the environment on GitHub that waits for you.
2. `make deploy WHAT=ai-gateway` gives that identity the right to change the app ([`pipeline.tf`](../../../ai-gateway/pipeline.tf)).
3. On GitHub, open the `ai-gateway` package, then Package settings, then **Manage Actions access**. Add this repository with the role **Write**. The image was first pushed from a Mac, so GitHub does not do this by itself, and Terraform cannot.

Before step 1 the workflow stops at once. Without step 2 it cannot use the app, and without step 3 it fails when it pushes the image. None of these change what is live, and deploying from a Mac works as before.

## Deploying from your Mac

From the top folder. For a change to the settings, limits or models, use `make deploy WHAT=ai-gateway` instead.

```
make plan WHAT=services/ai-gateway                    # what is live, and what a deploy would put there
make deploy WHAT=services/ai-gateway                  # the newest commit on GitHub's main
make rollback WHAT=services/ai-gateway TO=<commit>    # an earlier one, or TO=sha256:<digest>
```

The last two show what will change and wait for you to type `yes`.

## Once, on a new Mac

1. In `services/ai-gateway/`: `cp .env.deploy.example .env.deploy` and fill it in. Git ignores that file.
2. `az login`, and `docker login ghcr.io` with a GitHub token that may write packages.
3. Have Docker running.

## What `make deploy` does

1. Stops if there are uncommitted changes, or if this is not the newest commit on GitHub's `main`. So what is live is always on GitHub. On GitHub an older commit is fine as long as `service/` has not changed since.
2. Runs `make check`. On GitHub a job before this one did.
3. Builds the image and starts Python in it once, to see that nothing is missing.
4. Asks you. On GitHub you approved already.
5. Pushes the image and gives the app that exact build, by digest. A tag can be moved; a digest cannot.
6. Waits until `/healthz` names the new commit (header `X-Gateway-Build`), a phone could ask for a challenge, and a model call without a session is refused.
7. If that does not happen within three minutes, puts the old build back and says so.

It ends with the `image` line for `ai-gateway/terraform.tfvars`. GitHub shows it on the run's page. Terraform reads it only when it makes the app, but without it a rebuild would bring back an older version.

## What it does not check

- **A real model call.** Try the app after a deploy. If you switched it on, you can also [call it from your computer](GATEWAY.md#calling-it-from-a-computer).
- **Problems on real phones.** Run `make logs` a while later ([LOGS.md](LOGS.md)).
- **Spending records and traces.** Look at `/status` in the app, and at the traces in Databricks.

If you stop it with Ctrl-C after typing `yes`, nothing is put back by itself. Use the `make rollback` line it printed.
A new build ends the old container, so an answer that is still running gets 15 seconds to finish.
