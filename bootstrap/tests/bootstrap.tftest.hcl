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
  mock_data "databricks_user" {
    defaults = { id = "9" }
  }
}
mock_provider "github" {}

run "only_approved_jobs_can_sign_in" {
  command = plan

  assert {
    condition = local.github_subjects == {
      gateway        = "repo:HuyD0@151226205/cloud-foundations@1486499203:environment:gateway"
      ai-gateway     = "repo:HuyD0@151226205/cloud-foundations@1486499203:environment:ai-gateway"
      infrastructure = "repo:HuyD0@151226205/cloud-foundations@1486499203:environment:infrastructure"
    }
    error_message = "Only jobs in this repo's three environments may sign in. Never trust pull requests or a bare branch."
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
  assert {
    condition     = keys(azuread_application.github) == ["ai-gateway", "gateway", "infrastructure"]
    error_message = "No other pipeline gets an identity."
  }
}

run "code_pipeline_is_limited" {
  command = plan

  assert {
    condition     = alltrue([for action in azurerm_role_definition.follow_code.permissions[0].actions : endswith(action, "/read")])
    error_message = "What it holds on the whole subscription may only read."
  }
  assert {
    condition     = !anytrue([for action in azurerm_role_definition.deploy_code.permissions[0].actions : strcontains(action, "*") || endswith(action, "/delete")])
    error_message = "It may not delete anything, and every right is named."
  }
}

run "infrastructure_pipeline_cannot_raise_itself" {
  command = plan

  assert {
    condition     = length(local.roles_it_may_give) == 6 && !strcontains(local.role_list, "8e3af657-a8ff-443c-a75c-2fe8c4bcb635") && !strcontains(local.role_list, "f58310d9-a9f6-439a-9e8d-f62e7b41a168") && !strcontains(local.role_list, "b24988ac-6180-42a0-ab88-20f7382dd24c")
    error_message = "It may give out only the roles its folders use, never Owner, Contributor or the right to give roles."
  }
  assert {
    condition     = length(split(local.role_list, azurerm_role_assignment.infrastructure_gives_roles.condition)) == 3
    error_message = "The limit must hold for giving a role and for taking one away."
  }
  assert {
    condition     = azurerm_role_assignment.infrastructure.role_definition_name == "Contributor"
    error_message = "It must not own the subscription."
  }
  assert {
    condition     = azurerm_role_assignment.infrastructure_settings.role_definition_name == "Storage Blob Data Reader"
    error_message = "It only needs to read the settings files."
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
  assert {
    condition     = azurerm_storage_container.settings.name == "settings" && azurerm_storage_container.settings.container_access_type == "private"
    error_message = "stack.sh keeps the settings files in a private container called settings."
  }
}

run "apps_state_is_given_to_no_pipeline" {
  command = plan
  assert {
    condition     = azurerm_storage_container.apps_state.name == "tfstate-apps" && azurerm_storage_container.apps_state.container_access_type == "private"
    error_message = "Apps in other repos keep their state in a private container called tfstate-apps."
  }
  assert {
    condition     = toset(keys(azurerm_role_assignment.infrastructure_state)) == toset(["state", "pipeline_state"])
    error_message = "It can hold passwords, so the infrastructure pipeline is not given it. It could still give itself access: pipelines.tf."
  }
}

run "github_gets_the_ids" {
  command = plan

  assert {
    condition     = length(github_actions_environment_variable.id) == 14 && github_actions_environment_variable.id["gateway/AZURE_TENANT_ID"].environment == "gateway"
    error_message = "The gateway environment needs its IDs."
  }
  assert {
    condition = { for name in ["RESOURCE_GROUP", "APP_NAME", "GATEWAY_IMAGE"] : name => github_actions_environment_variable.id["ai-gateway/${name}"].value } == {
      RESOURCE_GROUP = "rg-ai-gateway-dev-eastus2"
      APP_NAME       = "ca-ai-gateway-dev-eastus2"
      GATEWAY_IMAGE  = "ghcr.io/huyd0/ai-gateway"
    }
    error_message = "The ai-gateway environment must name the app as ai-gateway/ does, and an image name has no capitals."
  }
}

run "admins_group" {
  command = plan

  assert {
    condition     = azuread_group.admins.display_name == "sg-platform-dev-admins" && length(azuread_group_member.admin) == 0
    error_message = "The group is named after the platform, and holds only you by default."
  }
}

run "a_second_databricks_name_joins_the_group" {
  command = plan
  variables {
    databricks_admins = ["me@example.com"]
  }

  assert {
    condition     = keys(databricks_group_member.admin) == ["me@example.com"] && databricks_group_member.admin["me@example.com"].member_id == "9"
    error_message = "A name listed in databricks_admins must be put in the Databricks group."
  }
}
