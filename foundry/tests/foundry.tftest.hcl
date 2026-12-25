# Offline: the providers are mocked and azure/'s values are made up.
mock_provider "azurerm" {
  mock_resource "azurerm_resource_group" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg" }
  }
  mock_resource "azurerm_cognitive_account" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/a" }
  }
  mock_resource "azurerm_databricks_access_connector" {
    defaults = {
      id       = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Databricks/accessConnectors/c"
      identity = { principal_id = "00000000-0000-4000-8000-000000000042" }
    }
  }
}
mock_provider "random" {
  mock_resource "random_id" {
    defaults = { hex = "a1b2c3" }
  }
}

override_data {
  target = data.terraform_remote_state.bootstrap
  values = {
    outputs = {
      admins_group = { object_id = "00000000-0000-4000-8000-000000000011" }
    }
  }
}

run "names_and_tags" {
  assert {
    condition     = azurerm_resource_group.ai.name == "rg-ai-platform-dev-eastus2-a1b2c3" && azurerm_cognitive_account.foundry.name == "aif-ai-platform-dev-eastus2-a1b2c3"
    error_message = "Names must be type, workload, environment, region, instance."
  }
  assert {
    condition = alltrue([
      for tags in [azurerm_resource_group.ai.tags, azurerm_cognitive_account.foundry.tags] :
      toset(keys(tags)) == toset(["workload", "env", "owner", "cost_center", "managed_by", "repo"])
    ])
    error_message = "Everything must carry the full set of tags."
  }
}

run "no_keys" {
  assert {
    condition     = !azurerm_cognitive_account.foundry.local_auth_enabled
    error_message = "API keys must stay off."
  }
}

run "only_the_gateway_calls_the_models" {
  assert {
    condition     = azurerm_role_assignment.gateway.principal_id == "00000000-0000-4000-8000-000000000042" && endswith(azurerm_role_assignment.gateway.role_definition_id, "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd")
    error_message = "Only the gateway's identity may call the shared models, and it may do nothing else."
  }
}

run "always_has_a_budget" {
  assert {
    condition     = azurerm_consumption_budget_resource_group.ai.amount == 20 && length(azurerm_consumption_budget_resource_group.ai.notification) == 3
    error_message = "Foundry must have a budget that sends alerts."
  }
}
