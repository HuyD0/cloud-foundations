# Bootstrap: the identities and state storage that the main config depends on.
# Runs with LOCAL state (it can't store its own state in the backend it creates).
# Run by hand with your Azure CLI login: terraform -chdir=bootstrap apply

locals {
  subscription_id = "ea936670-dda1-4884-8467-49c225bf3e83"
  tenant_id       = "7f6a2cf9-5e4e-46ae-95d4-74016c1df1a6"
  rg_name         = "rg-databricks-dbx-dev"
  location        = "eastus2"
  github_owner    = "HuyD0"
  github_repo     = "sample-dbx-tf"
  github_owner_id = "151226205"
  github_repo_id  = "1486499203"
  account_id      = "617a10e3-e106-4d01-bc34-524981fc9683"
  workspace_id    = "7405609799238491"
}

provider "azurerm" {
  features {}
  storage_use_azuread = true
  subscription_id = local.subscription_id
  tenant_id       = local.tenant_id
}

provider "azuread" {
  tenant_id = local.tenant_id
}

provider "databricks" {
  alias      = "account"
  host       = "https://accounts.azuredatabricks.net"
  account_id = local.account_id
  profile    = "dbx-sand-account"
}

# --- State storage (Azure Blob) ---

resource "azurerm_storage_account" "tfstate" {
  name                            = "sttfstatehuydo"
  resource_group_name             = local.rg_name
  location                        = local.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  account_kind                    = "StorageV2"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  https_traffic_only_enabled      = true

  blob_properties {
    versioning_enabled = true
  }
}

resource "azurerm_storage_container" "tfstate" {
  name                  = "tfstate"
  storage_account_id    = azurerm_storage_account.tfstate.id
  container_access_type = "private"
}

# --- Entra app for GitHub Actions OIDC ---

resource "azuread_application" "github" {
  display_name     = "github-sample-dbx-tf"
  sign_in_audience = "AzureADMyOrg"
}

resource "azuread_service_principal" "github" {
  client_id = azuread_application.github.client_id
}

resource "azuread_application_federated_identity_credential" "main" {
  application_id = azuread_application.github.id
  display_name   = "gh-main-id"
  audiences      = ["api://AzureADTokenExchange"]
  issuer         = "https://token.actions.githubusercontent.com"
  subject        = "repo:${local.github_owner}@${local.github_owner_id}/${local.github_repo}@${local.github_repo_id}:ref:refs/heads/main"
}

resource "azuread_application_federated_identity_credential" "pull_request" {
  application_id = azuread_application.github.id
  display_name   = "gh-d7fa837b4b0c"
  audiences      = ["api://AzureADTokenExchange"]
  issuer         = "https://token.actions.githubusercontent.com"
  subject        = "repo:${local.github_owner}@${local.github_owner_id}/${local.github_repo}@${local.github_repo_id}:pull_request"
}

resource "azurerm_role_assignment" "github_blob" {
  scope                = azurerm_storage_account.tfstate.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azuread_service_principal.github.object_id
}

# --- Databricks CI service principal (account level) ---

resource "databricks_service_principal" "ci" {
  provider     = databricks.account
  display_name = "sp-github-sample-dbx-tf"
}

resource "databricks_mws_permission_assignment" "ci_workspace" {
  provider     = databricks.account
  workspace_id = local.workspace_id
  principal_id = databricks_service_principal.ci.id
  permissions  = ["USER"]
}

resource "databricks_service_principal_federation_policy" "ci_main" {
  provider             = databricks.account
  service_principal_id = databricks_service_principal.ci.id
  description          = "GitHub Actions main (ID subject)"
  oidc_policy = {
    issuer    = "https://token.actions.githubusercontent.com"
    audiences = [local.account_id]
    subject   = "repo:${local.github_owner}@${local.github_owner_id}/${local.github_repo}@${local.github_repo_id}:ref:refs/heads/main"
  }
}

resource "databricks_service_principal_federation_policy" "ci_pull_request" {
  provider             = databricks.account
  service_principal_id = databricks_service_principal.ci.id
  description          = "GitHub Actions PRs (ID subject)"
  oidc_policy = {
    issuer    = "https://token.actions.githubusercontent.com"
    audiences = [local.account_id]
    subject   = "repo:${local.github_owner}@${local.github_owner_id}/${local.github_repo}@${local.github_repo_id}:pull_request"
  }
}
