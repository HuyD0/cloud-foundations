# Offline: the provider is mocked.
mock_provider "azurerm" {
  mock_resource "azurerm_log_analytics_workspace" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.OperationalInsights/workspaces/log" }
  }
}

run "costs_nothing_while_idle" {
  assert {
    condition     = [for p in azurerm_container_app_environment.apps.workload_profile : p.workload_profile_type] == ["Consumption"]
    error_message = "Any profile but Consumption has a fixed monthly fee."
  }
  assert {
    condition     = azurerm_container_app_environment.apps.infrastructure_subnet_id == null
    error_message = "A network of its own brings a load balancer, which is billed by the hour."
  }
}

run "logs_stay_free_together_with_the_gateways" {
  assert {
    condition     = (azurerm_log_analytics_workspace.apps.daily_quota_gb + 0.1) * 31 < 5
    error_message = "This limit and the gateway's 0.1 GB a day must fit in the 5 GB a month Azure gives free."
  }
}

run "names_stay_the_same" {
  assert {
    condition     = azurerm_container_app_environment.apps.name == "cae-apps-dev-eastus2" && azurerm_resource_group.apps.name == "rg-apps-dev-eastus2"
    error_message = "The apps' web addresses depend on it, so its name carries no random ending."
  }
}
