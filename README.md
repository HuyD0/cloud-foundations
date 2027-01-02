# Cloud foundations

What my projects share on Azure, Databricks and Google Cloud, all in Terraform. It can be
destroyed and rebuilt. Each folder has its own state, and each is built from what the ones
before it recorded, so nothing needs editing after a rebuild.

[Family Hub on the Mac](local/family-hub/README.md) has a separate named tunnel and login agents. It stays outside bulk deployments and teardown.

| Order | Folder | What it makes | Deployed by |
|---|---|---|---|
| Once | [`bootstrap/`](bootstrap/README.md) | State storage, the admins group, the pipelines' identities, this repo's GitHub protections | You, from your machine |
| 1 | [`azure/`](azure/README.md) | Databricks workspace and its storage | `infrastructure` workflow, or you |
| 2 | [`foundry/`](foundry/README.md) | Microsoft Foundry: the models, the gateway's identity, a budget | The same |
| 3 | [`databricks/`](databricks/README.md) | Catalog, schemas, SQL warehouse, who may use what | The same |
| 4 | [`databricks-gateway/`](databricks-gateway/README.md) | The AI gateway's provider and model services | `gateway` workflow on every merge, or you |
| 5 | [`ai-gateway-foundation/`](ai-gateway-foundation/README.md) | Optional, and kept: the personal AI gateway's identity, which the model providers trust, and its address | You, once |
| 6 | [`ai-gateway/`](ai-gateway/README.md) | Optional: the gateway itself, its spend tables and its traces | `infrastructure` workflow, or you. The first time after the console steps |
| 7 | [`app-hosting/`](app-hosting/README.md) | Kept: the environment where web apps run behind Azure's built-in sign-in. The apps are not here | You, once |
| 8 | [`gcp/`](gcp/README.md) | Google project with a budget, and Gemini access from Azure without keys | You, once it is configured |
| Optional | [Container CI](ci-jobs/README.md) | One isolated Linux test worker with a manual trigger | Trusted Mac, by name only |

**Running locally on a Mac?** [Set up k3d and Argo CD](local/README.md) with Docker Desktop. The [optional course alpha](local/course/README.md) uses local PostgreSQL and a separate Microsoft login. Its setup is independent of the hosted stacks. See [web releases on the Mac](local/course/RELEASES.md) to let passing builds update Alpha and promote the same image after owner approval.

For an installed AI gateway, use [Mac gateway delivery](local/gateway/DELIVERY.md).
GitHub checks the code. On the Mac, `make gateway-review` prepares it without switching traffic.
Normal delivery asks before switching and makes no model requests. Paid tests are available
on demand. If a check fails during the switch, the Mac tries to restore the previous version.
The Azure workflow stays separate.

After deploying a web app, you can [give it a custom address](app-domains/README.md). The optional `app-domains/` folder checks Cloudflare DNS and connects HTTPS in Azure. Run it by name from your Mac. It stays out of bulk commands and GitHub deployments.

These folders are infrastructure only. Code that runs on it is kept apart:

| Folder | What it is | Goes live with |
|---|---|---|
| [`services/ai-gateway/`](services/ai-gateway/README.md) | The program inside the personal AI gateway's container | `ai-gateway` workflow when a change to it is merged, or `make deploy WHAT=services/ai-gateway` |

The apps are not here. BotLane, BotLane Play and Daily Drill each have a repo of their own, and an app's own
infrastructure stays in that repo, under `infra/`.

Away from your Mac? [Work from the cloud](docs/CLOUD.md): change and check this repo, and approve deployments, from a browser or phone.

New here? Read [how it fits together](docs/ARCHITECTURE.md), then [why it is built this way](docs/DECISIONS.md).
Unfamiliar words are in the [glossary](docs/GLOSSARY.md). Changing something? See [common changes](docs/MAINTAINING.md).

Want to learn from it? Take the [guided tour](docs/LEARN.md): Terraform, sign-in without passwords, and `azurerm` against `azapi`, using this repo's own code.

The shared hosting environment is running with a signed-in web app. Remaining checks are listed in [`DECISIONS.md`](docs/DECISIONS.md#not-proven-yet).

## One set of commands

The same verbs work for every folder. `WHAT` says which one, and `make help` lists them.

| Command | Infrastructure, such as `WHAT=azure` | Code, such as `WHAT=services/ai-gateway` |
|---|---|---|
| `make check` | Format, validity and tests, offline | Tests and a scan for private details, offline |
| `make plan` | What a deploy would change | What is live, and what a deploy would put there |
| `make deploy` | Applies it, after you type `yes` | Builds it and makes it live, after you type `yes` |
| `make rollback` | None: undo the commit and deploy again | Goes back to the build in `TO=<commit>` |
| `make destroy` | Removes it, after you type `yes` | None: destroy what it runs on |
| `make logs` | None | [What went wrong lately](services/ai-gateway/docs/LOGS.md), or all about one request |

`make sync` and `make query` copy the AI traces to your Mac and [query them for nothing](docs/TRACES.md).
[What costs money](docs/COSTS.md) says what to ask about before running it.
`make issues` shows the [open problems](docs/ISSUES.md). Security findings are never in it: they stay on the owner's computer.

GitHub runs these same commands, so a workflow says when and for which folder, and the `Makefile` says what
happens. [`stack.sh`](stack.sh) does the work for infrastructure.

## Alpha and beta

| Stage | Where it runs | Who uses it | Gets there with |
|---|---|---|---|
| Alpha | Your Mac, with a local model. Nothing hosted, nothing billed | You, in the Simulator or in the dev copies of the apps on your own iPhone | `make -C services/ai-gateway dev` or `dev-phone`, from any branch. A pull request with the label `alpha` goes to the iPhone by itself ([how](docs/ALPHA.md)) |
| Beta | Everything this repo builds, and the apps in TestFlight | You, and anyone you invite | `make deploy` from `main`, after you type `yes` |

Azure and Databricks names say `dev`, and that is beta. They were chosen before beta had a name, and changing them
would rebuild everything. So treat what is called `dev` with care: the TestFlight apps depend on it.

## Build, destroy, rebuild

You need Terraform 1.17 or newer, the Azure, Databricks and GitHub CLIs, and Python 3. You must be Owner of
the Azure subscription, Global Administrator in Entra ID, a Databricks account admin, and admin of the
GitHub repo, which must already have the name in `settings.json`.

```shell
az login && gh auth login
make bootstrap            # once
make plan                 # what would change, without changing it
make deploy WHAT=all      # everything, in order
make destroy WHAT=all     # everything, in reverse; bootstrap stays
make deploy WHAT=gcp      # only the folder you name
```

Terraform shows its plan at every folder and waits for you to type `yes`. If a step fails, fix
the cause and run the same command again.

- **`make destroy` deletes all data** in the workspace, its catalog, Foundry and the Google project. Do not
  keep the only copy of anything there.
- That includes Daily Drill's progress, prompts and traces. Its progress cannot be recreated: export it first.
  See [after a rebuild](databricks/README.md#daily-drill-after-a-rebuild).
- `ai-gateway-foundation/`, `ai-gateway/` and `gcp/` are skipped until their `terraform.tfvars` exists.
- `make settings-save` copies those files to the state storage, and `make settings-restore` gets them back.
- `make destroy WHAT=all` leaves `ai-gateway-foundation/` and `app-hosting/` alone. Rebuilding the first would break the gateway's sign-in to Anthropic and OpenAI. Rebuilding the second would change the apps' web addresses.
- **The workspace gets a new address on every rebuild.** Daily Drill must be given the new one, and `make deploy WHAT=ai-gateway` gives it to the gateway:
  `terraform -chdir=databricks output -raw workspace_host`
- While things are down, the `gateway` and `ai-gateway` workflows fail. That is expected. `infrastructure` builds everything again,
  so do not approve it if you want things to stay down.

## Deploying from GitHub

On the Mac, `make check` reserves one turn across the selected folders. When the Mac is
busy, a focused check arriving in the next two minutes can go ahead of a waiting full
check. A pull request check gets a ten-minute head start over work in arrival order.
Main and scheduled checks keep their arrival order. An idle slot starts work immediately,
and a running job always keeps its turn. These rules apply inside the shared Mac queue.

Use `LOCAL_CI_PURPOSE=development make check` for a full check you are waiting on.
Use `LOCAL_CI_PURPOSE=required` for a mandatory local gate. Both keep normal priority.
See [how to check the shared slot](runners/README.md#check-the-shared-slot) for an
offline rehearsal and help with waits.

[Disposable runners on a Mac](runners/README.md) handle selected private Linux checks in a fresh Apple container per job. Public pull requests still run on GitHub.

After `bootstrap`, GitHub Actions deploys the Azure and Databricks folders and the personal AI gateway's code. The
same `make` commands still work from your own machine. No passwords or keys are stored: Azure and Databricks trust
GitHub's own token, only for this repo, and only after you approve the job.

| Workflow | Runs | Can sign in to a cloud? |
|---|---|---|
| `checks` | On pull requests, changed folders and scripts. On `main`, scripts and the gateway service, plus all folders for infrastructure changes | **No.** Offline tests only, so a pull request from a stranger is harmless |
| `gateway` | When a change to `databricks-gateway/` is merged | Yes, after approval, as an identity that can change only the gateway |
| `ai-gateway` | When a change to `services/ai-gateway/service/` is merged. It needs [setting up once](services/ai-gateway/docs/DEPLOY.md#deploying-from-github) | Yes, after approval, as an identity that can only give that one app a new build |
| `infrastructure` | When a change to `azure/`, `foundry/`, `databricks/`, `ai-gateway/` or `settings.json` is merged, or by hand for any of the five folders | Yes, after approval, as an identity that in practice controls the subscription |

1. Open a pull request. `main` accepts only pull requests whose checks passed.
2. Merge it.
3. Approve the job that starts. Both Terraform workflows ask twice: before it may look, and again when its page lists what
   would change. With nothing to change it does not ask the second time.

This repo is public, so its logs are too: they show the names of things that change, not their IDs or values. An error from Azure or
Databricks can still name an ID. For the lines of your settings an error is about, run `make plan` on your machine.
No workflow deletes or replaces anything by itself. When that is what you want, start `infrastructure` from the
Actions tab with **Allow deleting and replacing things** ticked. Removing a whole folder is `make destroy`, from your machine.

**Changed a `terraform.tfvars` file?** Git does not see it. Run `make settings-save`, then start `infrastructure` by
hand. GitHub always uses the saved copy, so an unsaved change would be undone by the next run.

The two Terraform workflows and the gateway app share one deployment queue. Terraform
approval records a fingerprint of planned changes. A changed or incomplete plan stops the deployment. Apply a prerequisite
separately if Terraform cannot plan its dependent folder yet. If a later folder changes
after a prerequisite is applied, review a fresh plan for the remaining work.

**A run that waits for you holds back the next one.** Reject it if you no longer want it.

Four folders stay on your machine, and are rarely touched:

| Folder | Why |
|---|---|
| `bootstrap/` | It decides what the workflows may do. A workflow that could change it could give itself anything |
| `ai-gateway-foundation/` | Built once and kept. It would need the right to hand out permissions in Entra ID, which is as good as being its administrator |
| `app-hosting/` | Built once and kept. The apps' web addresses depend on it |
| `gcp/` | It signs in to Google as you, to reach your billing account |

## Who uses this

| App | How it gets in | What it uses here |
|---|---|---|
| **Daily Drill** (`langgraph` repo) | A Databricks App. Databricks makes its identity, and its own bundle asks for what it needs | The workspace, the catalog, model service `gpt_mini` or Databricks' own Claude |
| **Phone apps** (`botlane`, `botlane-play`) | Not at all. They call the personal AI gateway, a small service with an Azure identity | A trace experiment each, which the gateway writes to |

The gateway calls the model providers itself, without keys, so the phone apps' model calls do not pass
through the Databricks gateway. Only their traces reach Databricks. It is built by `ai-gateway-foundation/`
and `ai-gateway/`. Its code is in [`services/ai-gateway/`](services/ai-gateway/README.md).

Do not add an app here just because it exists. Add something when an app needs it and cannot make it itself.

## How it is laid out

One subscription. Microsoft's guidance is a subscription per environment, and allows one
subscription when the same person runs every environment under the same rules, which is the case
here. The environment is in every name and tag, so a second one would not collide.

Inside it, a resource group holds things that are built and destroyed together:

| Resource group | Holds | Lifetime |
|---|---|---|
| `rg-tfstate-shared-eastus2` | Terraform state | Permanent |
| `rg-platform-dev-eastus2-<random>` | Databricks workspace and its storage | Rebuilt |
| `rg-ai-platform-dev-eastus2-<random>` | Microsoft Foundry and the gateway's identity for it | Rebuilt |
| `rg-ai-gateway-dev-eastus2` | The personal AI gateway: its identity and hosting environment (kept), and its container, storage and tables (rebuilt) | Permanent |
| `rg-apps-dev-eastus2` | The environment web apps run in, and its logs | Permanent |
| each app's own | The app | The app's repo decides |

Entra ID is the one place that says who is in a group. Azure roles and Databricks both follow it.

Foundry's models are reached through the Databricks AI gateway only. That gives one place for
permissions, limits and usage. Apps cannot call Foundry directly.

## Names and tags

Shared settings, tags included, are in `settings.json`. Where state lives is in `backend.json`. Neither
holds secrets. Do not put personal details in names or tags.

Azure names follow Microsoft's
[convention](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-best-practices/resource-naming)
and [abbreviations](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-best-practices/resource-abbreviations):
`<type>-<workload>-<environment>-<region>-<instance>`. Things that are rebuilt get a random instance,
because deleted names stay reserved for a while.

| Thing | Pattern | Example |
|---|---|---|
| Resource group | `rg-...` | `rg-platform-dev-eastus2-a1b2c3` |
| Databricks workspace, access connector | `dbw-...`, `dbac-...` | `dbw-platform-dev-eastus2-a1b2c3` |
| Storage account (no hyphens, 24 characters) | `st...` | `stplatformdeveus2a1b2c3` |
| Foundry account | `aif-...` | `aif-ai-platform-dev-eastus2-a1b2c3` |
| Model deployment in Foundry | the model's own name | `gpt-5.4-mini` |
| Budget | `budget-<workload>-<environment>` | `budget-ai-platform-dev` |
| An app's identity | `id-<app>-<environment>-<region>` | `id-ai-gateway-dev-eastus2` |
| Container Apps environment, container app | `cae-...`, `ca-...` | `ca-ai-gateway-dev-eastus2` |
| Entra group | `sg-<workload>-<environment>-<role>` | `sg-platform-dev-admins` |
| A pipeline, in Entra and Databricks | `github-actions-<repo>-<GitHub environment>` | `github-actions-cloud-foundations-gateway` |
| Databricks-only group | `<workload>-<environment>-<role>` | `platform-dev-deployers` |
| Catalog | `<workload>_<environment>` | `platform_dev` |
| Schema | the app or purpose | `platform_dev.ai_gateway`, `platform_dev.ai_gateway_traces` |
| Credential, external location | `<catalog>_<purpose>` | `platform_dev_storage`, `platform_dev_foundry` |
| Gateway model service | the model's family, no version | `platform_dev.ai_gateway.gpt_mini` |
| Gateway provider service | `<provider>_provider` | `platform_dev.ai_gateway.foundry_provider` |
| Trace experiment | `/ai-gateway-traces/<app>` | `/ai-gateway-traces/botlane` |
| SQL warehouse | `<workload>-<environment>-<purpose>` | `platform-dev-shared` |
| Google project | `<workload>-<environment>-<random>` | `ai-platform-dev-a1b2c3` |

Unity Catalog names use underscores so that SQL needs no quotes. A model service is named after
the family so that moving it to a newer model changes nothing in the apps.

Everything that can be tagged carries the same six: `workload`, `env`, `owner`, `cost_center`,
`managed_by`, `repo`. On Google they are labels. Schemas set their own `workload`,
and model services are tagged with their `provider`.

## Who can do what

No identity made here has a password or a key. Permissions go to groups.

| Who | Is | Can do |
|---|---|---|
| You | Subscription Owner, Databricks account admin | Everything. Approves every deployment |
| `sg-platform-dev-admins` | You, and anyone in `admins` | Administer the workspace, own the catalog, build in Foundry |
| `platform-dev-deployers` | The `gateway` workflow | Manage the `ai_gateway` schema and use the Foundry credential |
| `github-actions-cloud-foundations-ai-gateway` | The `ai-gateway` workflow | Give the personal AI gateway's app a new build. Nothing in Databricks |
| `github-actions-cloud-foundations-infrastructure` | The `infrastructure` workflow | Contributor on the subscription, and a Databricks account admin. It can give out six named roles and no others, and has nothing in Entra ID |
| The personal AI gateway | `id-ai-gateway-dev-eastus2` | Write to its trace experiments and its spend tables, use the shared warehouse. No model service |
| Daily Drill | An identity Databricks makes | What its own bundle asks for |
| `dbac-platform-...` | The workspace | Data on one storage account |
| `dbac-ai-platform-...` | The gateway | Call OpenAI models on one Foundry account |

On Azure the `gateway` workflow can read all state and write only its own. The `ai-gateway` workflow can read no
state. It can change one container app, which also means choosing the code that runs as the personal AI gateway.

The `infrastructure` workflow is the powerful one. Treat approving it as signing in as yourself: it can change or
remove anything in the subscription, the saved state included. It cannot make itself Owner or change Entra ID.

Rules for anything added later:

- One identity per app or pipeline, never shared. Sign-in links instead of passwords.
- Give a role on the one resource or schema that needs it, not on the subscription or catalog. The `infrastructure` workflow is the one exception.
- A workflow that hands out permissions waits for approval and runs only from `main`. Pull requests never sign in.

**Know this:** your GitHub account can approve changes to everything on Azure and Databricks here, so protect it with
a passkey or two-factor sign-in.
Do not put secrets in Terraform state: the `gateway` and `infrastructure` workflows can read it.

## Checks

For a first check in Codex Cloud or a fresh local checkout, run `make ci-review`
from the project root. It needs Bash, GNU Make and Python 3.9 or later. It uses
no cloud accounts or network. The same command runs in the existing scripts
job before merge. The required result still depends on scripts, folder selection
and every selected matrix job.

The offline cases in `.ci/routes.py` exercise the production folder picker,
including both consumers of model settings, moves between stacks and the
unknown infrastructure fallback. When adding a stack or service, update the
consumer map in `.ci-review.json` and its examples together. Investigate any
missing or extra route before changing the expectation. Use
`python3 -IB .ci/review.py --evidence /path/outside/checkout/new.json` to keep a
private diagnostic. This records routing assertions only. Check actual job
results separately. The two portable files `.ci/ci.py` and `.ci/selection.py`
come from the shared CI tool. Refresh them together from a reviewed export.

```shell
make check                  # everything
make check WHAT=azure       # one folder
make check WHAT=scripts     # shellcheck, the whole-repository check, and the tests of stack.sh and the Makefile
```

They sign in to nothing and need Terraform, Python 3.12 and Docker. On a Linux cloud machine without Docker,
[`tools/cloud-setup.sh`](docs/CLOUD.md) installs what they need. The `checks` workflow runs them for the folders
a pull request changes. Shared infrastructure inputs such as `settings.json` check every folder.
On main, infrastructure changes run the full set. Other pushes keep the scripts and gateway service checks.

The whole-repository check is `tests/repo-test.py`. It fails on an ID, email address, home path or known kind of key
in the files as they are now, a file over 5 MB, or daily log limits that together pass the free amount. It runs on
every pull request, guides included. Run `python3 -IB tests/repo-test.py` before you push: it takes under a second,
and a key that was pushed must be replaced, not just deleted. If it flags a value that is made up, or public and the
same for everyone, allow it with the reason in the list the message names.

### Optional local gateway

The [migration and recovery guide](local/gateway/README.md) covers private installation, isolated
PostgreSQL tracing, credit-aware model selection and rollback. The separate
[identity root](gateway-identity/README.md) is never run by bulk lifecycle commands. No hostname or
trust is enabled by merging the code alone.

To check Gemini or OpenAI from a signed-in computer while keeping the phone models unchanged,
start with the [offline tester check](local/gateway/README.md#check-one-provider-from-a-computer).
