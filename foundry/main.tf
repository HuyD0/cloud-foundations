# Microsoft Foundry: one account for the environment, with the models apps share. Apps reach them
# through the Databricks AI gateway, which signs in with the managed identity below. No keys.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  backend  = jsondecode(file("${path.module}/../backend.json"))

  workload = "ai-platform"
  name     = "${local.workload}-${local.settings.environment}-${local.settings.location}-${random_id.build.hex}"
  tags     = merge(local.settings.tags, { workload = local.workload, env = local.settings.environment })

  # By ID, because Microsoft is renaming these roles.
  role_ids = {
    foundry_user = "53ca6127-db72-4b80-b1b0-d745d6d5456d" # build in projects and call every model
    openai_user  = "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd" # call OpenAI models, nothing else
  }
  roles = { for name, id in local.role_ids : name => "/subscriptions/${local.settings.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/${id}" }
}

data "terraform_remote_state" "bootstrap" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "bootstrap.tfstate" })
}

resource "random_id" "build" {
  byte_length = 3
}

resource "azurerm_resource_group" "ai" {
  name     = "rg-${local.name}"
  location = local.settings.location
  tags     = local.tags
}

resource "azurerm_cognitive_account" "foundry" {
  name                       = "aif-${local.name}"
  custom_subdomain_name      = "aif-${local.name}" # signing in without a key needs it
  resource_group_name        = azurerm_resource_group.ai.name
  location                   = azurerm_resource_group.ai.location
  kind                       = "AIServices"
  sku_name                   = "S0"
  project_management_enabled = true
  local_auth_enabled         = false # no API keys
  tags                       = local.tags

  identity {
    type = "SystemAssigned"
  }
}

# Pay per token: a deployment costs nothing until it is called.
resource "azurerm_cognitive_deployment" "model" {
  for_each = var.models

  name                   = each.key
  cognitive_account_id   = azurerm_cognitive_account.foundry.id
  version_upgrade_option = "OnceCurrentVersionExpired" # no surprise upgrades

  model {
    format  = "OpenAI"
    name    = each.value.model
    version = each.value.version
  }

  sku {
    name     = "GlobalStandard"
    capacity = each.value.capacity
  }
}

# --- Who can use it ---

resource "azurerm_role_assignment" "admins" {
  scope              = azurerm_cognitive_account.foundry.id
  role_definition_id = local.roles.foundry_user
  principal_id       = data.terraform_remote_state.bootstrap.outputs.admins_group.object_id
  principal_type     = "Group"
}

# The managed identity the Databricks AI gateway calls the models with. Apps have no direct
# access, so every shared call goes through the gateway's permissions, limits and usage records.
resource "azurerm_databricks_access_connector" "gateway" {
  name                = "dbac-${local.name}"
  resource_group_name = azurerm_resource_group.ai.name
  location            = azurerm_resource_group.ai.location
  tags                = local.tags

  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_role_assignment" "gateway" {
  scope              = azurerm_cognitive_account.foundry.id
  role_definition_id = local.roles.openai_user
  principal_id       = azurerm_databricks_access_connector.gateway.identity[0].principal_id
  principal_type     = "ServicePrincipal"
}

# --- Budget ---

resource "azurerm_consumption_budget_resource_group" "ai" {
  name              = "budget-${local.workload}-${local.settings.environment}"
  resource_group_id = azurerm_resource_group.ai.id
  amount            = var.monthly_budget
  time_grain        = "Monthly"

  time_period {
    start_date = formatdate("YYYY-MM-01'T'00:00:00Z", timestamp())
  }

  dynamic "notification" {
    for_each = [50, 80, 100]
    content {
      operator      = "GreaterThanOrEqualTo"
      threshold     = notification.value
      contact_roles = ["Owner"]
    }
  }

  lifecycle {
    ignore_changes = [time_period] # the month it was created
  }
}
