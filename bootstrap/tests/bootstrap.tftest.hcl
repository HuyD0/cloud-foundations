# Offline: every provider is mocked.
mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = { object_id = "00000000-0000-4000-8000-000000000003" }
  }
  mock_resource "azurerm_storage_account" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/state" }
  }
  mock_resource "azurerm_storage_container" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/state/blobServices/default/containers/c" }
  }
}
mock_provider "azuread" {
  mock_resource "azuread_application" {
    defaults = { id = "/applications/00000000-0000-0000-0000-000000000001", client_id = "00000000-0000-4000-8000-000000000004" }
  }
  mock_resource "azuread_service_principal" {
    defaults = { object_id = "00000000-0000-4000-8000-000000000005" }
  }
}
mock_provider "databricks" {
  alias = "account"
  mock_resource "databricks_group" {
    defaults = { id = "7" }
  }
}
mock_provider "github" {}

run "only_approved_jobs_can_sign_in" {
  command = plan

  assert {
    condition = local.github_subjects == {
      gateway     = "repo:HuyD0@151226205/cloud-foundations@1486499203:environment:gateway"
      foundations = "repo:HuyD0@151226205/cloud-foundations@1486499203:environment:foundations"
    }
    error_message = "Only jobs in this repo's two environments may sign in. Never trust pull requests or a bare branch."
  }
  assert {
    condition     = alltrue([for e in github_repository_environment.pipeline : length(e.reviewers[0].users) == 1 && !e.can_admins_bypass])
    error_message = "Every environment must wait for the owner's approval."
  }
  assert {
    condition     = alltrue([for name, p in github_repository_environment_deployment_policy.main_only : p.branch_pattern == "main"]) && keys(github_repository_environment_deployment_policy.main_only) == keys(local.pipelines)
    error_message = "Every environment must accept main only."
  }
}

run "gateway_pipeline_is_limited" {
  command = plan

  assert {
    condition     = azurerm_role_assignment.gateway_read_state.role_definition_name == "Storage Blob Data Reader"
    error_message = "The gateway pipeline may only read the other folders' state."
  }
}

run "foundations_pipeline_cannot_make_admins" {
  command = plan

  assert {
    condition     = length(regexall("GuidEquals \\{${local.assignable_role_ids}\\}", azurerm_role_assignment.foundations_roles.condition)) == 2
    error_message = "Giving and taking away roles must both be limited to the list."
  }
  assert {
    condition = length(setintersection(values(local.assignable_roles), [
      "8e3af657-a8ff-443c-a75c-2fe8c4bcb635", # Owner
      "b24988ac-6180-42a0-ab88-20f7382dd24c", # Contributor
      "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9", # User Access Administrator
      "f58310d9-a9f6-439a-9e8d-f62e7b41a168", # Role Based Access Control Administrator
    ])) == 0
    error_message = "The pipeline must never be able to hand out an administrator role."
  }
}

run "main_is_protected" {
  command = plan

  assert {
    condition     = github_repository_ruleset.main.enforcement == "active" && one(github_repository_ruleset.main.rules[0].required_status_checks[0].required_check).context == "all-checks"
    error_message = "main must need a passing pull request."
  }
  assert {
    condition     = github_actions_repository_permissions.repo.sha_pinning_required
    error_message = "Actions must be fixed to exact commits."
  }
}

run "state_storage_is_closed" {
  command = plan

  assert {
    condition     = !azurerm_storage_account.state.shared_access_key_enabled && !azurerm_storage_account.state.allow_nested_items_to_be_public
    error_message = "State storage must allow no keys and no public access."
  }
}

run "github_gets_the_ids" {
  command = plan

  assert {
    condition     = length(github_actions_environment_variable.id) == 8 && github_actions_environment_variable.id["gateway/AZURE_TENANT_ID"].environment == "gateway"
    error_message = "Each environment needs its own IDs."
  }
}

run "admins_group" {
  command = plan

  assert {
    condition     = azuread_group.admins.display_name == "sg-platform-dev-admins" && length(azuread_group_member.admin) == 0
    error_message = "The group is named after the platform, and holds only you and the foundations pipeline by default."
  }
}
