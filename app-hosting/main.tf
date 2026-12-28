# Where web apps that need Azure's built-in sign-in run. Only the place: each app, its sign-in and its data
# belong to that app's own repo. Half of every app's web address comes from this environment, and the apps'
# sign-in registrations name that address. So it is kept, and has no random ending.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  workload = "apps"
  name     = "${local.workload}-${local.settings.environment}-${local.settings.location}"
  tags     = merge(local.settings.tags, { workload = local.workload, env = local.settings.environment })
}

resource "azurerm_resource_group" "apps" {
  name     = "rg-${local.name}"
  location = local.settings.location
  tags     = local.tags
}

# The standard kind. The gateway and the slides use express, which wakes faster but has no built-in sign-in.
# With only the Consumption profile Azure charges nothing for the environment itself. Any other profile
# brings a fixed monthly fee.
resource "azurerm_container_app_environment" "apps" {
  name                       = "cae-${local.name}"
  resource_group_name        = azurerm_resource_group.apps.name
  location                   = azurerm_resource_group.apps.location
  logs_destination           = "log-analytics"
  log_analytics_workspace_id = azurerm_log_analytics_workspace.apps.id
  tags                       = local.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

# What the apps print. Azure gives 5 GB a month free for the whole account, and the gateway's logs may use
# 3.1 of it, so the daily limit here is small. When it is reached, Azure drops lines until the next day.
resource "azurerm_log_analytics_workspace" "apps" {
  name                = "log-${local.name}"
  resource_group_name = azurerm_resource_group.apps.name
  location            = azurerm_resource_group.apps.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  daily_quota_gb      = 0.05
  tags                = local.tags
}
