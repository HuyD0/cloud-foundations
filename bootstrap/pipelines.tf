# Who GitHub Actions is in Azure, Entra and Databricks. No passwords: each cloud trusts GitHub's
# own token, and only for a job that runs in the matching GitHub environment (github.tf).
#
#   gateway      deploys databricks-gateway/ and can do nothing else
#   ai-gateway   puts a new build of services/ai-gateway/ live and can do nothing else
#
# Everything else is built from your own machine. A pipeline for that would need to be a Databricks
# account admin and to control the whole Azure subscription.

locals {
  # The same names in GitHub, Entra and Databricks.
  pipelines = { for name in ["gateway", "ai-gateway"] : name => "github-actions-${local.settings.github_repo}-${name}" }

  # GitHub puts the repo's name and its ID in the token, so renaming the repo means
  # changing settings.json and applying this folder again.
  github_repo_subject = "repo:${local.settings.github_owner}@${local.settings.github_owner_id}/${local.settings.github_repo}@${local.settings.github_repo_id}"
  github_subjects     = { for name in keys(local.pipelines) : name => "${local.github_repo_subject}:environment:${name}" }
  github_issuer       = "https://token.actions.githubusercontent.com"
}

# --- Entra: one app per pipeline ---

resource "azuread_application" "github" {
  for_each = local.pipelines

  display_name            = each.value
  sign_in_audience        = "AzureADMyOrg"
  prevent_duplicate_names = true
}

resource "azuread_service_principal" "github" {
  for_each = local.pipelines

  client_id = azuread_application.github[each.key].client_id
}

resource "azuread_application_federated_identity_credential" "github" {
  for_each = local.github_subjects

  application_id = azuread_application.github[each.key].id
  display_name   = "github-${each.key}"
  audiences      = ["api://AzureADTokenExchange"]
  issuer         = local.github_issuer
  subject        = each.value
}

# What ai-gateway may do in Azure is in ai-gateway/pipeline.tf, beside the app it changes.

# --- The gateway pipeline: its own state, and reading what the other folders recorded ---

resource "azurerm_role_assignment" "gateway_state" {
  scope                = azurerm_storage_container.pipeline_state.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azuread_service_principal.github["gateway"].object_id
}

resource "azurerm_role_assignment" "gateway_read_state" {
  scope                = azurerm_storage_container.state.id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = azuread_service_principal.github["gateway"].object_id
}

# It belongs to the Databricks account, not to a workspace, so it survives a rebuild.
# databricks/ gives it access to the current workspace.
resource "databricks_service_principal" "gateway" {
  provider     = databricks.account
  display_name = local.pipelines["gateway"]
}

resource "databricks_service_principal_federation_policy" "gateway" {
  provider = databricks.account

  service_principal_id = databricks_service_principal.gateway.id
  description          = "GitHub Actions, environment gateway"
  oidc_policy = {
    issuer    = local.github_issuer
    audiences = [local.settings.databricks_account_id]
    subject   = local.github_subjects["gateway"]
  }
}
