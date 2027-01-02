# Common changes

Each change is one or two lines in one file. Make it in a pull request. Once merged, update your
copy of `main` and run the command.

For an optional [one-run Linux CI worker](../ci-jobs/README.md), start with the offline check.
Check the application’s local privacy command and single-job workflow together.
A separate named deployment and a separate approval for each run are required.
After a timeout, follow [Check and recover](../ci-jobs/README.md#check-and-recover).
Confirm the job has stopped and its one-use registration is gone before another trial.

For a web address, follow [Connect and maintain an app domain](../app-domains/README.md). Those commands run on the Mac and keep the private list of domains out of settings backups.

Every deploy below of an Azure or Databricks folder can also be the `infrastructure` workflow: merge and approve, or
start it by hand ([how](../README.md#deploying-from-github)). After changing a `terraform.tfvars`, run `make settings-save` first.

| I want to | Change | Then run |
|---|---|---|
| Put a new version of the personal AI gateway's code live | The code in [`services/ai-gateway/`](../services/ai-gateway/README.md), in a pull request | Merge, then approve the `ai-gateway` job. Or `make deploy WHAT=services/ai-gateway` |
| Change which model answers a phone feature | [`ai-gateway/models.auto.tfvars`](../ai-gateway/models.auto.tfvars), see [below](#changing-a-model) | `make deploy WHAT=ai-gateway` |
| Trace another app behind the personal AI gateway | Add it to `traced_apps` in `ai-gateway/terraform.tfvars` | `make deploy WHAT=ai-gateway` |
| Move a model service to a newer model | `model` on its line in `gateway.auto.tfvars`. For a Foundry model, add it to `models` in [`foundry/variables.tf`](../foundry/variables.tf) first | `make deploy WHAT="foundry databricks"` if Foundry changed. The gateway deploys itself on merge |
| Add a model service | A new line in `gateway.auto.tfvars`, named after the model's family | A pull request |
| Change how many requests an app may make | `requests_per_minute` in `gateway.auto.tfvars` | A pull request |
| Add an admin | `admins` in `bootstrap/terraform.tfvars`, which Git ignores because names do not belong in a public repo | `make bootstrap` |
| Change a tag, the region or the environment name | [`settings.json`](../settings.json) | `make deploy WHAT=all`. A new region or name rebuilds everything, so `dev` stays the name of [beta](../README.md#alpha-and-beta) |
| Change the monthly budget | `monthly_budget` in `foundry/`, `monthly_budget` in `gcp/terraform.tfvars` | `make deploy WHAT="foundry gcp"` |
| Rename the GitHub repo | `github_repo` in `settings.json`, after renaming on GitHub | `make bootstrap` |
| Use newer provider versions | In the folder: `terraform init -upgrade`, then `terraform providers lock -platform=linux_amd64 -platform=darwin_arm64 -platform=windows_amd64` | The checks |

## Adding a provider to the gateway

1. In [`databricks-gateway/ai_gateway.tf`](../databricks-gateway/ai_gateway.tf) copy the `foundry` provider block. Name it `<provider>_provider`.
2. Give each entry in `model_services` a `provider`, and use it to pick the provider service.
3. Prefer a managed identity. If the provider only takes a key, never put it in a `.tf` or `.tfvars`
   file: Terraform writes it to its state.
4. Add a test in `tests/`.

## Adding a folder

1. Copy `versions.tf` from a folder that uses the same cloud, and give the backend its own `key`.
2. Read what you need from earlier folders with `terraform_remote_state`. Do not copy values.
3. Take names and tags from `settings.json`, following the table in the top README.
4. Add the folder to `FOLDERS` in `stack.sh`, in build order, and to `built_on` if a later folder reads it.
5. Give it a README and a test. `make` and the `checks` workflow find it by its `versions.tf`.

## Rules that keep it easy to maintain

- One place for each fact. Names and tags are in `settings.json`, gateway settings in
  `gateway.auto.tfvars`. Nothing is typed twice.
- Every promise has a test. If you change who can do what, change the test in the same commit.
- A comment says why, not what. Keep them short and in plain words.
- When a doc and the code disagree, fix the doc in the same change.
- When you prove something on the list in [`DECISIONS.md`](DECISIONS.md), take it off the list.

## Checks

```shell
make check                  # everything
make check WHAT=<folder>    # one folder
```

They need no sign-in and create nothing.

## Changing a model

**In BotLane, the person picks the model** in Settings › AI & Models › Model. Their pick answers every online
feature, or the app says why it can't. The gateway never swaps in another one. What they can pick from is `choices`
in [`models.auto.tfvars`](../ai-gateway/models.auto.tfvars), cheapest first. Until they pick, `default` answers, and
a test checks that it is one of the cheapest. Adding or removing a choice needs no new app. BotLane Play and Daily Drill
have no such setting yet: they ask for a feature, such as `play-planner`, and `default` or `by_feature` answers.

Pick from the names in [`prices.py`](../services/ai-gateway/service/prices.py):

| Whose model | Written as | Example |
|---|---|---|
| Anthropic's | its own name | `claude-haiku-5-5` |
| OpenAI's, at OpenAI | `openai/<model>` | `openai/gpt-6-luna` |
| OpenAI's, in Microsoft Foundry | `foundry/<deployment>` | `foundry/gpt-5.4-mini` |
| Google's | `google/<model>` | `google/gemini-3.5-flash-lite` |

1. If the model is not in that list, add its price from the lab's pricing page, merge it and run
   `make deploy WHAT=services/ai-gateway`. The gateway refuses a model without a price, so this comes first. One
   in Foundry must also be in `models` in [`foundry/`](../foundry/README.md). Before the first Foundry model is
   chosen, run `make deploy WHAT=foundry` once: it records the account's ID for the gateway.
   Before the first Google model, set up and deploy [`gcp/`](../gcp/README.md), which needs a Google billing account.
2. To offer it in BotLane, add it to `choices` in a pull request, with a name to show in `NAMES` in `prices.py`. For an
   app with no setting, try it on one feature with a line in `by_feature`. Say why, with the test scores once there are
   any. Never give a `botlane-` feature its own line: the person's pick would seem not to work. A test refuses it.
3. On the Mac gateway, [stage and install it](../local/gateway/README.md#change-the-models).
   In Azure run `make deploy WHAT=ai-gateway`. Then use that feature on a phone. After the first Foundry or
   Google model, wait a few minutes: a new permission needs them to be passed on.
4. To go back, undo the line and run the same command.

## Which checks run on a pull request and on main

The scripts job runs on every change. It covers the local course, the Alpha
controller and the runner scripts. A local gateway change also needs the
gateway service tests, which import its code. A mixed change combines all
affected folders. The selector checks both sides of a move. Shared infrastructure
inputs such as settings, backend configuration or Terraform outside a known
stack select every folder. On main, compare all commits in the push and expand
any stack change to every folder. Other pushes still check the gateway service
for the Mac delivery gate. Documentation and CI edits alone do not trigger
Terraform. A missing revision or failed comparison stops CI. Add a case to `tests/make-test.sh` when changing
these rules. Keep the required final check and the scripts job in place.

## Adding a service

Code goes in `services/<name>/`, with its own README, tests and a Makefile that has `check`, `plan`, `deploy`,
`rollback` and `logs`. The top Makefile and the `checks` workflow find it by that file. If its tests read a file in another folder,
add that file to [`changed-folders.sh`](../tools/changed-folders.sh). What it runs on goes in a Terraform folder at the top. An app with its own
releases keeps its own repo.
