# Who GitHub Actions is in Azure, Entra and Databricks. No passwords: each cloud trusts GitHub's
# own token, and only for a job that runs in the matching GitHub environment (github.tf).
#
#   gateway          deploys databricks-gateway/ and can do nothing else
#   ai-gateway       puts a new build of services/ai-gateway/ live and can do nothing else
#   infrastructure   deploys azure/, foundry/, databricks/, databricks-gateway/ and ai-gateway/. In practice it
#                    controls the subscription and the Databricks account: see the end of this file
#
# This folder, app-hosting/, ai-gateway-foundation/ and gcp/ are built from your own machine.

locals {
  # The same names in GitHub, Entra and Databricks.
  pipelines = { for name in ["gateway", "ai-gateway", "infrastructure"] : name => "github-actions-${local.settings.github_repo}-${name}" }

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

# --- The ai-gateway pipeline: what its two roles contain ---
# ai-gateway/pipeline.tf says on what it holds them, beside the app it changes.

resource "azurerm_role_definition" "deploy_code" {
  role_definition_id = uuidv5("url", "https://${local.pipelines["ai-gateway"]}/roles/deploy_code") # known before it is made, so a test can check the list below
  name               = "${local.pipelines["ai-gateway"]}-deploy"
  scope              = "/subscriptions/${local.settings.subscription_id}"
  description        = "Put a new build in a container app. Managed by Terraform (bootstrap/)."

  permissions {
    actions = [
      "Microsoft.App/containerApps/read",
      "Microsoft.App/containerApps/write",
      # Azure may ask for these two when an app that uses them is changed. Alone they allow nothing.
      "Microsoft.App/managedEnvironments/join/action",
      "Microsoft.ManagedIdentity/userAssignedIdentities/assign/action",
    ]
  }
}

# Azure answers "is the change done yet?" at the subscription, not at the app. This reads that answer only.
resource "azurerm_role_definition" "follow_code" {
  role_definition_id = uuidv5("url", "https://${local.pipelines["ai-gateway"]}/roles/follow_code") # known before it is made, so a test can check the list below
  name               = "${local.pipelines["ai-gateway"]}-follow"
  scope              = "/subscriptions/${local.settings.subscription_id}"
  description        = "See whether a change to a container app has finished. Managed by Terraform (bootstrap/)."

  permissions {
    actions = [
      "Microsoft.App/locations/containerappOperationResults/read",
      "Microsoft.App/locations/containerappOperationStatuses/read",
    ]
  }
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

# --- The infrastructure pipeline ---
# It builds resource groups, workspaces and access from nothing, so it needs broad rights. Three things it does
# not get: anything in Entra ID, a way to write new roles, and a way to give out any but the six below, to
# itself or anyone else. What guards the rest is GitHub's side: only main, and only after you approve.

locals {
  subscription = "/subscriptions/${local.settings.subscription_id}"

  # Every role the folders it deploys give out. A new one is added here first, by you.
  roles_it_may_give = concat(
    [
      "ba92f5b4-2d11-453d-a403-e96b0029c9fe", # Storage Blob Data Contributor: azure/
      "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3", # Storage Table Data Contributor: ai-gateway/
      "53ca6127-db72-4b80-b1b0-d745d6d5456d", # Foundry User: foundry/
      "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd", # Cognitive Services OpenAI User: foundry/ and ai-gateway/
    ],
    [for role in [azurerm_role_definition.deploy_code, azurerm_role_definition.follow_code] : role.role_definition_id], # ai-gateway/
  )
  role_list = join(", ", local.roles_it_may_give)
}

resource "azurerm_role_assignment" "infrastructure" {
  scope                = local.subscription
  role_definition_name = "Contributor"
  principal_id         = azuread_service_principal.github["infrastructure"].object_id
}

# https://learn.microsoft.com/azure/role-based-access-control/delegate-role-assignments-examples
resource "azurerm_role_assignment" "infrastructure_gives_roles" {
  scope                = local.subscription
  role_definition_name = "Role Based Access Control Administrator"
  principal_id         = azuread_service_principal.github["infrastructure"].object_id
  condition_version    = "2.0"
  condition            = <<-EOT
    (
     (!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'}))
     OR
     (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {${local.role_list}})
    )
    AND
    (
     (!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'}))
     OR
     (@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {${local.role_list}})
    )
  EOT
}

resource "azurerm_role_assignment" "infrastructure_state" {
  for_each = {
    state          = azurerm_storage_container.state.id
    pipeline_state = azurerm_storage_container.pipeline_state.id
  }

  scope                = each.value
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azuread_service_principal.github["infrastructure"].object_id
}

# The settings files Git ignores. Reading them is all it needs. It could give itself more: see the list above.
resource "azurerm_role_assignment" "infrastructure_settings" {
  scope                = azurerm_storage_container.settings.id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = azuread_service_principal.github["infrastructure"].object_id
}

# It signs in to Databricks as the same Entra identity, so there is no federation policy.
resource "databricks_service_principal" "infrastructure" {
  provider = databricks.account

  application_id = azuread_application.github["infrastructure"].client_id
  external_id    = azuread_service_principal.github["infrastructure"].object_id
  display_name   = local.pipelines["infrastructure"]
  force          = true # Databricks may have added it from Entra already
}

# Giving a group or a program access to a workspace is done at the account, and only an account admin may.
resource "databricks_service_principal_role" "infrastructure" {
  provider = databricks.account

  service_principal_id = databricks_service_principal.infrastructure.id
  role                 = "account_admin"
}

# This group owns the catalog and what is in it, and administers the workspace.
resource "databricks_group_member" "infrastructure" {
  provider = databricks.account

  group_id  = databricks_group.admins.id
  member_id = databricks_service_principal.infrastructure.id
}
