# Offline: every provider is mocked and the other folders' values are made up.
mock_provider "azurerm" {
  mock_resource "azurerm_storage_account" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/st" }
  }
  mock_resource "azurerm_role_assignment" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/providers/Microsoft.Authorization/roleAssignments/r" }
  }
}
mock_provider "azapi" {
  mock_resource "azapi_resource" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/cae" }
  }
}
mock_provider "databricks" {
  mock_resource "databricks_mlflow_experiment" {
    defaults = { id = "111" }
  }
  mock_resource "databricks_schema" {
    defaults = { id = "platform_dev.ai_gateway_traces" }
  }
}
mock_provider "databricks" {
  alias = "account"
  mock_resource "databricks_service_principal" {
    defaults = { id = "8" }
  }
}
mock_provider "random" {
  mock_resource "random_id" {
    defaults = { hex = "a1b2c3" }
  }
}

override_data {
  target = data.terraform_remote_state.foundation
  values = {
    outputs = {
      identity_client_id  = "00000000-0000-4000-8000-000000000021"
      identity_object_id  = "00000000-0000-4000-8000-000000000022"
      identity_id         = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id"
      identity_name       = "id-ai-gateway-dev-eastus2"
      audience_client_id  = "00000000-0000-4000-8000-000000000031"
      resource_group_name = "rg-ai-gateway-dev-eastus2"
    }
  }
}
override_data {
  target = data.terraform_remote_state.bootstrap
  values = { outputs = { admins_group = { name = "sg-platform-dev-admins" } } }
}
override_data {
  target = data.terraform_remote_state.azure
  values = { outputs = { workspace = { id = "1" } } }
}
override_data {
  target = data.terraform_remote_state.databricks
  values = { outputs = { workspace_host = "https://adb-1.1.azuredatabricks.net", warehouse_id = "abc", gateway_catalog = "platform_dev" } }
}

variables {
  subscription_id       = "00000000-0000-0000-0000-000000000000"
  tenant_id             = "00000000-0000-4000-8000-000000000001"
  databricks_account_id = "00000000-0000-4000-8000-000000000002"
  image                 = "ghcr.io/example/gateway@sha256:0000000000000000000000000000000000000000000000000000000000000000"
  traced_apps           = ["app-one", "app-two"]
  trace_app             = "app-two"
  anthropic             = { organization_id = "o", workspace_id = "w", service_account_id = "s", federation_rule_id = "r", model = "m" }
  openai                = { identity_provider_id = "p", service_account_id = "s", model = "m" }
}

run "express_and_small" {
  assert {
    condition     = azapi_resource.environment.body.properties == { environmentMode = "Express" }
    error_message = "The environment must be express, with no log destination."
  }
  assert {
    condition     = azurerm_container_app.gateway.template[0].min_replicas == 0 && azurerm_container_app.gateway.template[0].max_replicas == 1 && azurerm_container_app.gateway.template[0].container[0].cpu == 0.25 && azurerm_container_app.gateway.template[0].container[0].memory == "0.5Gi"
    error_message = "One small copy at most, and none while idle."
  }
  assert {
    condition     = azurerm_container_app.gateway.ingress[0].external_enabled && azurerm_container_app.gateway.ingress[0].target_port == 8080
    error_message = "The gateway listens on port 8080 and is reachable from outside."
  }
  assert {
    condition     = !contains(["cae-ai-gateway", "cae-gw-express"], output.environment_name) && !contains(["gw-probe", "gw-express"], output.app_name)
    error_message = "The names must not collide with the hand-made test resources."
  }
}

run "settings_and_no_secrets" {
  assert {
    condition = toset([for e in azurerm_container_app.gateway.template[0].container[0].env : e.name]) == toset([
      "AZURE_CLIENT_ID", "ANTHROPIC_WIF_AUDIENCE", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID",
      "ANTHROPIC_SERVICE_ACCOUNT_ID", "ANTHROPIC_WORKSPACE_ID", "ANTHROPIC_MODEL", "OPENAI_WIF_AUDIENCE",
      "OPENAI_IDENTITY_PROVIDER_ID", "OPENAI_SERVICE_ACCOUNT_ID", "OPENAI_MODEL", "DATABRICKS_HOST",
      "DATABRICKS_TRACE_EXPERIMENT_ID", "MLFLOW_TRACING_SQL_WAREHOUSE_ID", "SPEND_STORAGE_ACCOUNT", "SPEND_TABLE",
    ])
    error_message = "The service gets exactly these sixteen settings."
  }
  assert {
    condition     = local.environment.ANTHROPIC_WIF_AUDIENCE == "api://00000000-0000-4000-8000-000000000031" && local.environment.OPENAI_WIF_AUDIENCE == local.environment.ANTHROPIC_WIF_AUDIENCE && local.environment.AZURE_CLIENT_ID == "00000000-0000-4000-8000-000000000021"
    error_message = "Both labs get the foundation's audience, and the service its identity."
  }
  assert {
    condition     = local.environment.SPEND_STORAGE_ACCOUNT == "staigatewaydeveus2a1b2c3" && local.environment.SPEND_TABLE == "spend"
    error_message = "The service must be told where its spend counters are."
  }
  assert {
    condition     = length(azurerm_container_app.gateway.secret) == 0 && length(azurerm_container_app.gateway.registry) == 0 && azurerm_container_app.gateway.identity[0].type == "UserAssigned"
    error_message = "The real service stores no secret and uses only the foundation's identity."
  }
}

run "storage_without_keys" {
  assert {
    condition     = !azurerm_storage_account.spend.shared_access_key_enabled && !azurerm_storage_account.spend.allow_nested_items_to_be_public && azurerm_storage_account.spend.name == "staigatewaydeveus2a1b2c3"
    error_message = "The storage account must allow no keys and no public access."
  }
  assert {
    condition     = azurerm_role_assignment.gateway["spend"].scope == "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/st/tableServices/default/tables/spend" && azurerm_role_assignment.gateway["spend"].principal_id == "00000000-0000-4000-8000-000000000022"
    error_message = "The gateway's role must cover its tables only, not the whole account."
  }
}

run "traces_in_unity_catalog" {
  assert {
    condition     = keys(databricks_mlflow_experiment.traces) == ["app-one", "app-two"] && databricks_mlflow_experiment.traces["app-two"].name == "/ai-gateway-traces/app-two" && databricks_mlflow_experiment.traces["app-two"].trace_location[0].uc_trace_location[0].table_prefix == "app_two"
    error_message = "Every traced app has its own experiment and tables, outside /Shared."
  }
  assert {
    condition     = length(databricks_grant.tables) == 8 && alltrue([for g in databricks_grant.tables : g.privileges == toset(["SELECT", "MODIFY"])]) && databricks_grant.tables["app-two/spans"].table == "platform_dev.ai_gateway_traces.app_two_otel_spans"
    error_message = "Trace tables need SELECT and MODIFY by name, on all four tables of each app."
  }
  assert {
    condition     = databricks_service_principal.gateway.application_id == "00000000-0000-4000-8000-000000000021" && databricks_service_principal.gateway.display_name != "ai-gateway-front"
    error_message = "The gateway is the foundation's identity, under a new name."
  }
}

run "probe_token_is_a_secret" {
  command = plan
  variables {
    probe_token = "made-up"
  }
  assert {
    condition     = one([for e in azurerm_container_app.gateway.template[0].container[0].env : e.secret_name if e.name == "PROBE_TOKEN"]) == "probe-token"
    error_message = "The token must reach the test image as a secret, not as a plain setting."
  }
}

run "refuses_a_movable_image" {
  command = plan
  variables {
    image = "ghcr.io/example/gateway:latest"
  }
  expect_failures = [var.image]
}

run "refuses_an_unknown_trace_app" {
  command = plan
  variables {
    trace_app = "other"
  }
  expect_failures = [var.trace_app]
}
