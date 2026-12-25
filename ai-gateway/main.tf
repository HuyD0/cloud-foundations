# The personal AI gateway: one small container that calls Anthropic and OpenAI and writes traces to
# Databricks, all as the identity from ai-gateway-foundation/. It stores no keys.
# Everything here can be destroyed and built again. Who the gateway is stays in the foundation.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  backend  = jsondecode(file("${path.module}/../backend.json"))

  foundation = data.terraform_remote_state.foundation.outputs
  azure      = data.terraform_remote_state.azure.outputs
  platform   = data.terraform_remote_state.databricks.outputs
  admins     = data.terraform_remote_state.bootstrap.outputs.admins_group

  workload = "ai-gateway"
  name     = "${local.workload}-${local.settings.environment}-${local.settings.location}"
  tags     = merge(local.settings.tags, { workload = local.workload, env = local.settings.environment })

  resource_group_id = "/subscriptions/${var.subscription_id}/resourceGroups/${local.foundation.resource_group_name}"

  # Whether there is a token is not a secret; the token is.
  has_probe_token = nonsensitive(var.probe_token != null)

  audience = "api://${local.foundation.audience_client_id}"

  # Exactly what the service reads. Lab IDs are not secrets, but they stay out of this public repo.
  environment = {
    AZURE_CLIENT_ID                 = local.foundation.identity_client_id
    ANTHROPIC_WIF_AUDIENCE          = local.audience
    ANTHROPIC_FEDERATION_RULE_ID    = var.anthropic.federation_rule_id
    ANTHROPIC_ORGANIZATION_ID       = var.anthropic.organization_id
    ANTHROPIC_SERVICE_ACCOUNT_ID    = var.anthropic.service_account_id
    ANTHROPIC_WORKSPACE_ID          = var.anthropic.workspace_id
    ANTHROPIC_MODEL                 = var.anthropic.model
    OPENAI_WIF_AUDIENCE             = local.audience
    OPENAI_IDENTITY_PROVIDER_ID     = var.openai.identity_provider_id
    OPENAI_SERVICE_ACCOUNT_ID       = var.openai.service_account_id
    OPENAI_MODEL                    = var.openai.model
    DATABRICKS_HOST                 = local.platform.workspace_host
    DATABRICKS_TRACE_EXPERIMENT_ID  = databricks_mlflow_experiment.traces[var.trace_app].id
    MLFLOW_TRACING_SQL_WAREHOUSE_ID = local.platform.warehouse_id

    # Where the spend counters are. With several tables, the names are separated by commas.
    SPEND_STORAGE_ACCOUNT = azurerm_storage_account.spend.name
    SPEND_TABLE           = join(",", sort([for table in azurerm_storage_table.spend : table.name]))
  }
}

data "terraform_remote_state" "foundation" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "ai-gateway-foundation.tfstate" })
}

data "terraform_remote_state" "bootstrap" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "bootstrap.tfstate" })
}

data "terraform_remote_state" "azure" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "azure.tfstate" })
}

data "terraform_remote_state" "databricks" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "databricks.tfstate" })
}

# Express wakes from zero in about 7 seconds; the standard mode took 23 to 35. The azurerm provider
# has no setting for it (checked in 5.16.0), hence azapi. No log settings means no log destination.
resource "azapi_resource" "environment" {
  type      = "Microsoft.App/managedEnvironments@2026-07-01"
  name      = "cae-${local.name}"
  parent_id = local.resource_group_id
  location  = local.settings.location
  tags      = local.tags

  body = {
    properties = {
      environmentMode = "Express"
    }
  }
}

resource "azurerm_container_app" "gateway" {
  name                         = "ca-${local.name}"
  resource_group_name          = local.foundation.resource_group_name
  container_app_environment_id = azapi_resource.environment.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption" # the only one express has
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.foundation.identity_id]
  }

  ingress {
    external_enabled = true
    target_port      = 8080
    transport        = "http"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 0
    max_replicas = 1

    container {
      name   = "gateway"
      image  = var.image
      cpu    = 0.25
      memory = "0.5Gi"

      dynamic "env" {
        for_each = local.environment
        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = local.has_probe_token ? ["probe-token"] : []
        content {
          name        = "PROBE_TOKEN"
          secret_name = env.value
        }
      }
    }

    # Azure adds this rule by itself. Naming it here keeps it from showing up as a change.
    http_scale_rule {
      name                = "http-scaler"
      concurrent_requests = "10"
    }
  }

  dynamic "secret" {
    for_each = local.has_probe_token ? ["probe-token"] : []
    content {
      name  = secret.value
      value = var.probe_token
    }
  }

  # The deploy script puts each new build's digest here. Terraform sets it only when the app is made.
  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }
}
