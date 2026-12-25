# Words used here

| Word | Meaning |
|---|---|
| Root (Terraform) | A folder you run `terraform apply` in. It has its own state |
| State | Terraform's record of what it built. Here it is kept in an Azure storage account |
| Remote state | One folder reading another folder's recorded outputs |
| Managed identity | An identity Azure gives to a resource. It has no password; Azure hands out its tokens only to that resource |
| Service principal | An identity for a program instead of a person. Entra ID and Databricks each have their own kind |
| Federated credential, federation policy | "Trust tokens from that other system, for exactly this caller." How GitHub signs in with no stored secret |
| GitHub environment | A named gate in GitHub. A job that uses it waits until its rules are met, here your approval and the `main` branch |
| Access connector | An Azure resource whose managed identity Databricks is allowed to use |
| Unity Catalog | Databricks' permission system. Names have three parts: `catalog.schema.thing` |
| Storage credential, service credential | A managed identity registered in Unity Catalog, for storage or for another cloud service |
| External location | A storage path that a storage credential may reach |
| Entitlement | What an identity may do in a workspace at all, before any permission on data: consumer, workspace or SQL access |
| Personal AI gateway | The small service that phone apps call. It calls the model providers and writes traces. Sometimes called the front. Not the same as the Databricks AI gateway |
| Workload identity federation | A provider accepting another system's short-lived token instead of a stored key |
| AI gateway (Unity Gateway) | The part of Databricks that passes model requests on to a provider and applies permissions and limits |
| Provider service | A gateway entry that knows how to reach and sign in to one provider |
| Model service | A gateway entry an app calls. It points at one model through a provider service |
| Foundry account | The Azure resource that holds model deployments |
| Deployment (Foundry) | A model made available under a name, with a limit on tokens per minute |
| Workload | What a group of resources is for. The second part of every name here |
