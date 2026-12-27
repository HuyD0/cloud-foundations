# Why it is built this way

Each choice, the reason, and where to check it. Use this to learn from, and to argue with.

| Choice | Why | Source |
|---|---|---|
| Names are `<type>-<workload>-<environment>-<region>-<instance>` | Microsoft's convention. A name cannot be changed later, so it holds only what stays true; everything else goes in tags | [Naming](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-best-practices/resource-naming), [abbreviations](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-best-practices/resource-abbreviations) |
| Two stages, alpha on a Mac and beta hosted, and no third | Alpha is free and beta is where a change is accepted. A hosted stage between them would cost money and care, and is worth it once people depend on beta staying up | [Alpha and beta](../README.md#alpha-and-beta) |
| Rebuilt things end in a random instance | Azure, Databricks and Google keep deleted names reserved for days or for ever. A fixed name could block a rebuild | |
| One subscription, a resource group per lifetime | Microsoft prefers a subscription per environment, and allows one when the same team runs them under the same rules. A resource group should hold things that are created and deleted together | [Subscriptions](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/landing-zone/design-area/management-application-environments), [organising resources](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-setup-guide/organize-resources) |
| Groups hold permissions, and live in Entra ID | Databricks recommends granting to groups and syncing them from Entra, so membership has one source | [Unity Catalog best practices](https://learn.microsoft.com/azure/databricks/data-governance/unity-catalog/best-practices), [groups](https://learn.microsoft.com/azure/databricks/admin/users-groups/groups) |
| A group owns the catalog, not a person | The creator of an object becomes its owner. If that person leaves, nobody can manage it | Same |
| Apps bring their own identity | Databricks Apps make one for each app, so a second one would go unused. The personal AI gateway's is made in a folder of its own that is never rebuilt, because Anthropic and OpenAI trust its object ID | [App authorization](https://learn.microsoft.com/azure/databricks/dev-tools/databricks-apps/auth) |
| Phone apps do not use the Databricks gateway | A phone has no Databricks or Entra identity, and the gateway could not tell phones apart | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| Serverless Databricks workspace | No virtual network or NAT gateway, so nothing is billed while idle | [`azure/README.md`](../azure/README.md) |
| The catalog is on our own storage | New workspaces in a region share one metastore, which here has no storage of its own. Our own storage is also what makes a clean destroy possible | |
| One Foundry account, no projects | Projects are for building agents in Foundry, and no app does | [Foundry rollout](https://learn.microsoft.com/azure/foundry/concepts/planning) |
| Foundry keys are switched off | A key gives full access with no roles and no record of who used it | [Foundry access control](https://learn.microsoft.com/azure/foundry/concepts/rbac-foundry) |
| Apps reach Foundry through the Databricks gateway | One place for permissions, limits and usage. The gateway signs in with a managed identity | [Service credential for Foundry](https://learn.microsoft.com/azure/databricks/ai-gateway/create-model-provider-services#authenticate-azure-openai-or-microsoft-foundry-with-a-service-credential) |
| Apps may call model services, not provider services | A provider service has no limits of its own and offers every model on its list. A model service is one model with a limit | [Model services](https://learn.microsoft.com/azure/databricks/ai-gateway/model-services) |
| Model services are named after a family, not a version | Upgrading the model then needs no change in any app | |
| One warehouse per permission list | Terraform replaces a warehouse's whole list of permissions. Two owners of one list would keep undoing each other, so Daily Drill has its own | [`databricks_permissions`](https://registry.terraform.io/providers/databricks/databricks/latest/docs/resources/permissions) |
| No provider key is stored | Foundry takes a managed identity, Databricks hosts Claude itself, and the personal AI gateway signs in to the labs with its Entra token | [`databricks-gateway/README.md`](../databricks-gateway/README.md) |
| Pull requests never sign in to a cloud | The repo is public, and a plan runs whatever code the pull request contains. The price is that the real plan is seen after merging, not before | [GitHub: OIDC](https://docs.github.com/actions/concepts/security/openid-connect) |
| GitHub deploys the Azure and Databricks folders too | One way for everything to go live, with a history and no computer needed. It used to stay on the Mac, because it needs a Databricks account admin with control of the subscription. That is still the cost. What limits it: `main` only, your approval twice, six roles it may give out, nothing in Entra ID | [GitHub: environments](https://docs.github.com/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) |
| Each pipeline has its own identity, and the two small ones stay | The everyday changes, a model or the gateway's code, never use the powerful one. The one that ships code cannot touch Databricks or any state. The cost: whoever may change the app chooses what runs as the gateway. Azure has no smaller right, so main only and your approval guard it | [`ai-gateway/pipeline.tf`](../ai-gateway/pipeline.tf) |
| The gateway's tests run in a job of their own, before you are asked | They bring packages that should not run beside a sign-in, and you approve only what passed | [`ai-gateway.yml`](../.github/workflows/ai-gateway.yml) |
| Actions are fixed to exact commits | A version tag can be moved to other code. Dependabot proposes updates | [GitHub: secure use](https://docs.github.com/actions/reference/security/secure-use) |
| `make` is the way in, for people and for GitHub | One set of verbs to learn. What a check or a deploy does can change without touching a workflow, and what passes here passes there | [`Makefile`](../Makefile) |
| A pull request checks only the folders it changes | Quicker as the repo grows. A shared file still checks all of them, and so does every merge to `main` | [`changed-folders.sh`](../tools/changed-folders.sh) |
| Logs in Azure and one command, no debugging server of our own | The command answers "what happened to this request" for a person or an assistant. Microsoft already has an MCP server that can search the same logs, if one is ever wanted. Express environments can only use the older way of saving logs, which Microsoft is retiring, so this may have to change | [`LOGS.md`](../services/ai-gateway/docs/LOGS.md) |
| Traces are queried from a copy on the Mac | A SQL warehouse costs money each time it wakes. The copy reads the tables' files directly, so it needs none. The tables stay in Delta: MLflow makes and fills them | [`TRACES.md`](TRACES.md) |
| `infrastructure` asks twice | Reading the real state already needs the powerful identity: Databricks shows accounts only to an account admin. So the first yes lets it look, and the second is for the list it found | [`infrastructure.yml`](../.github/workflows/infrastructure.yml) |
| What the workflows may do is decided in `bootstrap/` | It is deployed only by you, so no workflow can widen its own rights | [`pipelines.tf`](../bootstrap/pipelines.tf) |
| No destroy workflow | One wrong click should not be able to delete everything | |
| The AI gateway is two folders | Its identity must stay, because the labs' trust is typed in by hand, and so must its address, because it is built into the iPhone apps. Everything else can be rebuilt freely | [`ai-gateway-foundation/README.md`](../ai-gateway-foundation/README.md) |
| The gateway's code is in this repo, apart from its Terraform | One person changes both, and a new app needs both. They stay in separate folders because they go live differently: code as a new image, infrastructure as a Terraform plan. The apps keep their own repos, because each has its own releases | [`services/ai-gateway/`](../services/ai-gateway/README.md) |
| Apps name a feature, the gateway picks the model | Models change often, and an app release is slow. The choice is in a committed file, so it is reviewed and has a history | [Changing a model](MAINTAINING.md#changing-a-model) |
| Apps speak Claude's request format to the gateway, whoever answers | One format to keep. For the other labs the gateway translates, so the apps do not change | [`responses.py`](../services/ai-gateway/service/responses.py), [`gemini.py`](../services/ai-gateway/service/gemini.py) |
| Prompts, and the questions that test them, live in the app's repo | A prompt ships with its app. A score means something only with the prompt's version and the model beside it | |
| Test runs may go through the gateway, as a person signed in to Entra | They then use the same models, checks and spending limits as the phones, and need no lab key. It used to be refused, because a shared key for tests would have let in anyone who had it. This is not a key: the owner has to sign in and hold a role, a program cannot, and it is off until it is set. The cost: a second way in to look after | [Calling it from a computer](../services/ai-gateway/docs/GATEWAY.md#calling-it-from-a-computer) |
| Test scores are kept in Git. Traces and counters may be lost | Rebuilding deletes traces, and they leave out the text, so they show cost and speed but not whether an answer was good | |
| Google's sign-in logs stay off | Google recommends them, but offers no daily limit for logs, and its spending caps do not cover them. Only the gateway's own identity is trusted, and the gateway records its own calls and sign-in errors. Turn them on if Google adds a limit | [Google's advice](https://docs.cloud.google.com/iam/docs/best-practices-for-using-workload-identity-federation), [what a cap covers](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps) |
| Gemini is called in Google's `global` location | It is the cheapest and has every model. The cost: Google may handle a request in any country. Montreal has two of the models at 10% more | [`gcp/README.md`](../gcp/README.md#models-and-locations) |
| One token audience for both labs | Simpler: one registration and one value to type. The cost: a token meant for one lab would also pass the other's rule, for the day it lasts. Both rules still pin the gateway's identity | [`ai-gateway-foundation/main.tf`](../ai-gateway-foundation/main.tf) |
| An app's experiments live with the app | They are the gateway's, not the platform's, so they are built and destroyed with it | [`ai-gateway/README.md`](../ai-gateway/README.md) |
| `azurerm` first, `azapi` only when it cannot do the job | `azurerm` is easier to read and has sensible defaults. `azapi` is used for the serverless workspace and for express Container Apps, with the reason beside each | [`LEARN.md`](LEARN.md#3-two-providers-for-one-cloud-azurerm-and-azapi), [Microsoft's comparison](https://learn.microsoft.com/azure/developer/terraform/provider-selection-azurerm-vs-azapi) |
| Budgets everywhere | A budget only sends e-mail. On Google a script also switches model calls off at the limit. On Foundry the per-minute limits and the budget are the only brakes | |

## Not proven yet

Every folder has been built once. These were checked against documentation and provider source only:

- Whether owning the catalog is enough for Daily Drill's bundle to give the app the model service.
- Whether Lakebase works in a serverless workspace. `drill cloud port` checks it without changing anything.
- Restoring Daily Drill's progress into a new workspace.
- The `gateway` workflow, end to end.
- The `ai-gateway` workflow. `make deploy` for the same code has worked from a Mac; on GitHub its sign-in, its Azure rights and its access to the image are new.
- The `infrastructure` workflow. Its rights are worked out from the documentation, so the first run may show one missing.
- A real destroy and rebuild, end to end.

When one of these is proven or fails, change this list.
