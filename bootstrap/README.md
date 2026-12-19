# Bootstrap

Creates the identities and state storage the main config depends on. Run it by hand, not in CI.

- **Azure:** state storage account `sttfstatehuydo` (container `tfstate`), Entra app `github-sample-dbx-tf` with GitHub OIDC trust, and a blob role for it.
- **Databricks (account):** CI service principal `sp-github-sample-dbx-tf`, its workspace assignment, and two federation policies (main and pull requests).
- **State:** stored in the same Azure Blob container under `bootstrap.tfstate`.

## Run

Sign in to Azure (`az login`) and to the account profile (`databricks auth login --profile dbx-sand-account`), then:

    terraform -chdir=bootstrap init -backend-config="resource_group_name=rg-databricks-dbx-dev" -backend-config="storage_account_name=sttfstatehuydo" -backend-config="container_name=tfstate" -backend-config="key=bootstrap.tfstate" -backend-config="use_azuread_auth=true"
    terraform -chdir=bootstrap plan
    terraform -chdir=bootstrap apply

## Not managed here

- The Unity Catalog secret `dbx_dev.default.anthropic_api_key`. Its value is entered by hand (`databricks secrets-uc create-secret`), so it never lives in code or state.
- GitHub repo variables (AZURE_CLIENT_ID, AZURE_TENANT_ID, AZURE_SUBSCRIPTION_ID, DATABRICKS_HOST, DATABRICKS_CLIENT_ID). These are IDs, not secrets, and can be set with `gh variable set`.

## Rebuilding from zero

The storage account must exist before the state can be stored in it. On an empty subscription, run the first apply with the backend block removed (local state), then restore the backend and migrate the state.

## Claude Workload Identity Federation (disabled)

`claude-wif.tf.example` documents an unmanaged Claude WIF test: the audience app, a test Databricks service principal and federation policy, and a Container Apps environment. Those resources exist but aren't managed by Terraform. The iOS app doesn't use them; it calls Claude directly. Rename the file to `claude-wif.tf` only if a backend is built and these should be managed.
