# Who GitHub Actions is in Azure, Entra and Databricks. No passwords: each cloud trusts GitHub's
# own token, and only for a job that runs in the matching GitHub environment (github.tf).
#
#   gateway       deploys databricks-gateway/ and can do nothing else
#   foundations   deploys every folder, so it is powerful: treat its approval like your own sign-in

locals {
  # The same names in GitHub, Entra and Databricks.
  pipelines = { for name in ["gateway", "foundations"] : name => "github-actions-${local.settings.github_repo}-${name}" }

  # GitHub puts the repo's name and its ID in the token, so renaming the repo means
  # changing settings.json and applying this folder again.
  github_repo_subject = "repo:${local.settings.github_owner}@${local.settings.github_owner_id}/${local.settings.github_repo}@${local.settings.github_repo_id}"
  github_subjects     = { for name in keys(local.pipelines) : name => "${local.github_repo_subject}:environment:${name}" }
  github_issuer       = "https://token.actions.githubusercontent.com"

  # The only roles the foundations pipeline may give to others. It cannot make anyone Owner,
  # itself included. Add a role here before a folder can assign it.
  assignable_roles = {
    storage_blob_data_contributor = "ba92f5b4-2d11-453d-a403-e96b0029c9fe" # azure/: the workspace's storage
    foundry_user                  = "53ca6127-db72-4b80-b1b0-d745d6d5456d" # foundry/: admins
    openai_user                   = "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd" # foundry/: the gateway
  }
  assignable_role_ids = join(", ", values(local.assignable_roles))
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

# --- The foundations pipeline: what you can do, minus making new admins in Azure ---

resource "azurerm_role_assignment" "foundations_state" {
  scope                = azurerm_storage_account.state.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azuread_service_principal.github["foundations"].object_id
}

resource "azurerm_role_assignment" "foundations_build" {
  scope                = "/subscriptions/${local.settings.subscription_id}"
  role_definition_name = "Contributor"
  principal_id         = azuread_service_principal.github["foundations"].object_id
}

resource "azurerm_role_assignment" "foundations_roles" {
  scope                = "/subscriptions/${local.settings.subscription_id}"
  role_definition_name = "Role Based Access Control Administrator"
  principal_id         = azuread_service_principal.github["foundations"].object_id
  description          = "May only give and take away the roles in bootstrap/pipelines.tf"
  condition_version    = "2.0"
  condition            = <<-EOT
    (
     (
      !(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})
     )
     OR
     (
      @Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {${local.assignable_role_ids}}
     )
    )
    AND
    (
     (
      !(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})
     )
     OR
     (
      @Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {${local.assignable_role_ids}}
     )
    )
  EOT
}

# In Databricks it signs in with its Entra token, so it needs no federation policy there.
# Only an account admin may register a managed identity with Databricks from a pipeline.
resource "databricks_service_principal" "foundations" {
  provider = databricks.account

  application_id           = azuread_application.github["foundations"].client_id
  external_id              = azuread_service_principal.github["foundations"].object_id
  display_name             = local.pipelines["foundations"]
  force                    = true  # Databricks may have added it from Entra already
  disable_as_user_deletion = false # a destroy deletes it, instead of leaving it switched off
}

resource "databricks_service_principal_role" "foundations" {
  provider = databricks.account

  service_principal_id = databricks_service_principal.foundations.id
  role                 = "account_admin"
}
