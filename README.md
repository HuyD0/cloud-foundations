# Cloud foundations

What my projects share on Azure, Databricks and Google Cloud, all in Terraform. It can be
destroyed and rebuilt. Each folder has its own state, and each is built from what the ones
before it recorded, so nothing needs editing after a rebuild.

| Order | Folder | What it makes | Deployed by |
|---|---|---|---|
| Once | [`bootstrap/`](bootstrap/README.md) | State storage, the admins group, the pipelines' identities, this repo's GitHub protections | You, from your machine |
| 1 | [`azure/`](azure/README.md) | Databricks workspace and its storage | `deploy` workflow, or you |
| 2 | [`foundry/`](foundry/README.md) | Microsoft Foundry: the models, the gateway's identity, a budget | `deploy` workflow, or you |
| 3 | [`databricks/`](databricks/README.md) | Catalog, schemas, SQL warehouse, who may use what | `deploy` workflow, or you |
| 4 | [`databricks-gateway/`](databricks-gateway/README.md) | The AI gateway's provider and model services | `gateway` workflow on every merge, `deploy`, or you |
| 5 | [`ai-gateway-foundation/`](ai-gateway-foundation/README.md) | Optional, and kept: the personal AI gateway's identity, which the model providers trust | You, once |
| 6 | [`ai-gateway/`](ai-gateway/README.md) | Optional: the gateway itself, its spend tables and its traces | You, after the console steps |
| 7 | [`gcp/`](gcp/README.md) | Google project with a budget, and Gemini access from Azure without keys | You, once it is configured |

An app's own infrastructure stays in that app's repo, under `infra/`.

New here? Read [how it fits together](docs/ARCHITECTURE.md), then [why it is built this way](docs/DECISIONS.md).
Unfamiliar words are in the [glossary](docs/GLOSSARY.md). Changing something? See [common changes](docs/MAINTAINING.md).

**None of this has been applied yet.**

## Build, destroy, rebuild

You need Terraform 1.9 or newer, the Azure, Databricks and GitHub CLIs, and Python 3. You must be Owner of
the Azure subscription, Global Administrator in Entra ID, a Databricks account admin, and admin of the
GitHub repo, which must already have the name in `settings.json`.

```shell
az login && gh auth login
./stack.sh bootstrap     # once
./stack.sh plan          # what would change, without changing it
./stack.sh up            # everything, in order
./stack.sh down          # everything, in reverse; bootstrap stays
./stack.sh up gcp        # only the folders you name
```

Terraform shows its plan at every folder and waits for you to type `yes`. If a step fails, fix
the cause and run the same command again.

- **`down` deletes all data** in the workspace, its catalog, Foundry and the Google project. Do not
  keep the only copy of anything there.
- That includes Daily Drill's progress, prompts and traces. Its progress cannot be recreated: export it first.
  See [after a rebuild](databricks/README.md#daily-drill-after-a-rebuild).
- `ai-gateway-foundation/`, `ai-gateway/` and `gcp/` are skipped until their `terraform.tfvars` exists.
- `down` leaves `ai-gateway-foundation/` alone. Rebuilding it would break the gateway's sign-in to Anthropic and OpenAI.
- **The workspace gets a new address on every rebuild.** Daily Drill must be given the new one, and `./stack.sh up ai-gateway` gives it to the gateway:
  `terraform -chdir=databricks output -raw workspace_host`
- While things are down, the `gateway` workflow fails. That is expected.

## Deploying from GitHub

After `bootstrap`, GitHub Actions can do the rest. No passwords or keys are stored: Azure and Databricks
trust GitHub's own token, only for this repo, and only after you approve the job.

| Workflow | Runs | Can sign in to a cloud? |
|---|---|---|
| `checks` | On every pull request and on `main` | **No.** Offline tests only, so a pull request from a stranger is harmless |
| `gateway` | When a change to `databricks-gateway/` is merged | Yes, after approval, as an identity that can change only the gateway |
| `deploy` | When you start it: **Actions > deploy > Run workflow** | Yes, after approval, as an identity that can build every folder |

1. Open a pull request. `main` accepts only pull requests whose checks passed.
2. Merge it.
3. Run `deploy` with `plan` and read what would change. Then run it with `deploy`. It refuses to delete or
   replace anything unless you tick `allow_delete`.

Both workflows run only from `main`. This repo is public, so their logs are too: they show the names of things
that change, not their IDs or values. There is no destroy workflow. That stays on your machine.

## Who uses this

| App | How it gets in | What it uses here |
|---|---|---|
| **Daily Drill** (`langgraph` repo) | A Databricks App. Databricks makes its identity, and its own bundle asks for what it needs | The workspace, the catalog, model service `gpt_mini` or Databricks' own Claude |
| **Phone apps** (`botlane`, `botlane-play`) | Not at all. They call the personal AI gateway, a small service with an Azure identity | A trace experiment each, which the gateway writes to |

The gateway calls the model providers itself, without keys, so the phone apps' model calls do not pass
through the Databricks gateway. Only their traces reach Databricks. It is built by `ai-gateway-foundation/`
and `ai-gateway/`, and only a test version of the service exists so far.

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
| `rg-ai-gateway-dev-eastus2` | The personal AI gateway: its identity (kept), and its container, storage and tables (rebuilt) | Permanent |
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
| `github-actions-...-foundations` | The `deploy` workflow | Build every folder: Contributor on the subscription, Databricks account admin. Can hand out only the three Azure roles listed in `bootstrap/pipelines.tf` |
| `sg-platform-dev-admins` | You, the `deploy` workflow, and anyone in `admins` | Administer the workspace, own the catalog, build in Foundry |
| `platform-dev-deployers` | The `gateway` workflow | Manage the `ai_gateway` schema and use the Foundry credential |
| The personal AI gateway | `id-ai-gateway-dev-eastus2` | Write to its trace experiments and its spend tables, use the shared warehouse. No model service |
| Daily Drill | An identity Databricks makes | What its own bundle asks for |
| `dbac-platform-...` | The workspace | Data on one storage account |
| `dbac-ai-platform-...` | The gateway | Call OpenAI models on one Foundry account |

On Azure the gateway pipeline can read all state and write only its own.

Rules for anything added later:

- One identity per app or pipeline, never shared. Sign-in links instead of passwords.
- Give a role on the one resource or schema that needs it, not on the subscription or catalog.
- A workflow that hands out permissions waits for approval and runs only from `main`. Pull requests never sign in.

**Know this:** the `deploy` identity is powerful, so your GitHub account is now a way into Azure and
Databricks. Protect it with a passkey or two-factor sign-in, and read a plan before you approve it.
Do not put secrets in Terraform state: the gateway pipeline can read it.

## Checks

The `checks` workflow runs these without signing in to anything:

```shell
terraform fmt -check -recursive
terraform init -backend=false && terraform validate && terraform test    # in each folder
shellcheck stack.sh tests/stack-test.sh
tests/stack-test.sh
```
