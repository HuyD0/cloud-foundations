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
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/containerApps/ca" }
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

override_resource {
  target = azapi_resource.app
  values = {
    id     = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/containerApps/ca"
    output = { hostname = "ca.example.com" }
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
      tester              = { tenant_id = "t", audience = "a", client_id = "c", scope = "Gateway.Test", role = "Gateway.Tester" }
      environment_id      = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/cae"
    }
  }
}
override_data {
  target = data.terraform_remote_state.bootstrap
  values = { outputs = {
    admins_group = { name = "sg-platform-dev-admins" }
    code_pipeline = {
      object_id      = "00000000-0000-4000-8000-000000000041"
      deploy_role_id = "/subscriptions/00000000-0000-0000-0000-000000000000/providers/Microsoft.Authorization/roleDefinitions/deploy"
      follow_role_id = "/subscriptions/00000000-0000-0000-0000-000000000000/providers/Microsoft.Authorization/roleDefinitions/follow"
    }
  } }
}
override_data {
  target = data.terraform_remote_state.azure
  values = { outputs = { workspace = { id = "1" } } }
}
override_data {
  target = data.terraform_remote_state.databricks
  values = { outputs = { workspace_host = "https://adb-1.1.azuredatabricks.net", warehouse_id = "abc", gateway_catalog = "platform_dev" } }
}

override_data {
  target = data.terraform_remote_state.foundry
  values = { outputs = {
    account_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/a"
    gateway    = { base_url = "https://a.openai.azure.com", models = ["n"] }
  } }
}

override_data {
  target = data.terraform_remote_state.gcp
  values = { outputs = { gemini = {
    project_id       = "project-a"
    token_scope      = "api://google-audience/.default"
    provider         = "projects/1/locations/global/workloadIdentityPools/pool/providers/entra"
    service_accounts = { ai-gateway = "gateway@project-a.iam.gserviceaccount.com" }
  } } }
}

variables {
  subscription_id       = "00000000-0000-0000-0000-000000000000"
  tenant_id             = "00000000-0000-4000-8000-000000000001"
  databricks_account_id = "00000000-0000-4000-8000-000000000002"
  image                 = "ghcr.io/example/gateway@sha256:0000000000000000000000000000000000000000000000000000000000000000"
  traced_apps           = ["app-one", "app-two"]
  trace_app             = "app-two"
  apps                  = {}
  limits                = {}
  spend_tables          = ["spend"]
  anthropic             = { organization_id = "o", workspace_id = "w", service_account_id = "s", federation_rule_id = "r" }
  models                = { default = "m" }
  openai                = { identity_provider_id = "p", service_account_id = "s", model = "m" }
}

run "small_and_in_the_kept_environment" {
  assert {
    condition     = endswith(azapi_resource.app.body.properties.environmentId, "/managedEnvironments/cae") && azapi_resource.app.name == "ca-ai-gateway-dev-eastus2"
    error_message = "The address stays the same only with the foundation's environment and an unchanged name."
  }
  assert {
    condition     = azapi_resource.app.body.properties.template.scale.maxReplicas == 1 && !can(azapi_resource.app.body.properties.template.scale.minReplicas) && azapi_resource.app.body.properties.template.containers[0].resources == { cpu = 0.25, memory = "0.5Gi" }
    error_message = "One small copy at most, and none while idle."
  }
  assert {
    condition     = azapi_resource.app.body.properties.configuration.ingress.external && azapi_resource.app.body.properties.configuration.ingress.targetPort == 8080
    error_message = "The gateway listens on port 8080 and is reachable from outside."
  }
  assert {
    condition     = !contains(["gw-probe", "gw-express"], output.app_name)
    error_message = "The names must not collide with the hand-made test resources."
  }
}

run "the_workflow_may_only_change_this_app" {
  assert {
    condition = { for name, a in azurerm_role_assignment.deploy : name => a.scope } == {
      app         = azapi_resource.app.id
      environment = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/cae"
      identity    = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id"
    }
    error_message = "The right to change things is for the app and what it uses, never for a resource group."
  }
  assert {
    condition     = alltrue([for a in values(azurerm_role_assignment.deploy) : a.principal_id == "00000000-0000-4000-8000-000000000041"]) && azurerm_role_assignment.follow.principal_id == "00000000-0000-4000-8000-000000000041"
    error_message = "Only the ai-gateway workflow gets these."
  }
  assert {
    condition     = endswith(azurerm_role_assignment.follow.role_definition_id, "/follow") && alltrue([for a in values(azurerm_role_assignment.deploy) : endswith(a.role_definition_id, "/deploy")])
    error_message = "On the whole subscription it gets the role that only reads."
  }
}

run "before_bootstrap_made_the_workflow" {
  command = plan
  override_data {
    target = data.terraform_remote_state.bootstrap
    values = { outputs = { admins_group = { name = "sg-platform-dev-admins" } } }
  }
  expect_failures = [data.terraform_remote_state.bootstrap]
}

run "settings_and_no_secrets" {
  assert {
    condition = toset([for e in azapi_resource.app.body.properties.template.containers[0].env : e.name]) == toset([
      "AZURE_CLIENT_ID", "ANTHROPIC_WIF_AUDIENCE", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID",
      "ANTHROPIC_SERVICE_ACCOUNT_ID", "ANTHROPIC_WORKSPACE_ID", "ANTHROPIC_MODEL", "OPENAI_WIF_AUDIENCE",
      "OPENAI_IDENTITY_PROVIDER_ID", "OPENAI_SERVICE_ACCOUNT_ID", "OPENAI_MODEL", "DATABRICKS_HOST",
      "DATABRICKS_TRACE_EXPERIMENT_ID", "MLFLOW_TRACING_SQL_WAREHOUSE_ID", "SPEND_STORAGE_ACCOUNT", "SPEND_TABLE",
    ])
    error_message = "With no apps set, the service gets exactly these sixteen settings."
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
    condition     = keys(azapi_resource.app.body.properties.configuration) == ["activeRevisionsMode", "ingress"] && azapi_resource.app.identity[0].type == "UserAssigned"
    error_message = "The real service stores no secret and uses only the foundation's identity."
  }
}

run "apps_and_limits" {
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["b", "a"], day_usd = 2 } }
    limits = { install_day_usd = 0.5 }
  }
  assert {
    condition     = jsondecode(local.environment.GATEWAY_APPS) == { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a", "b"], trace_experiment = "111", day_usd = 2 } }
    error_message = "The service must get each app with its models, its experiment and its own limit."
  }
  assert {
    condition     = [local.environment.INSTALL_DAY_USD, local.environment.INSTALL_MONTH_USD, local.environment.APP_DAY_USD, local.environment.PROVIDER_MONTH_USD, local.environment.NEW_INSTALLS_PER_DAY] == ["0.5", "10", "5", "90", "20"]
    error_message = "Limits that are not set must keep their defaults."
  }
}

run "no_way_in_from_a_computer_unless_asked" {
  variables {
    apps = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
  }
  assert {
    condition     = !contains(keys(local.environment), "GATEWAY_TESTER")
    error_message = "The tester's way in must be closed by default."
  }
}

run "a_tester_of_one_app" {
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
    tester = { app = "app-one" }
  }
  assert {
    condition     = jsondecode(local.environment.GATEWAY_TESTER) == { tenant_id = "t", audience = "a", client_id = "c", scope = "Gateway.Test", role = "Gateway.Tester", app = "app-one", day_usd = 1 }
    error_message = "The service must be told what to check, whose models are meant, and the tester's own limit."
  }
}

run "a_tester_before_the_foundation_is_ready" {
  command = plan
  override_data {
    target = data.terraform_remote_state.foundation
    values = { outputs = {
      identity_client_id  = "i"
      identity_object_id  = "o"
      identity_id         = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id"
      identity_name       = "n"
      audience_client_id  = "a"
      resource_group_name = "rg"
      environment_id      = "/subscriptions/s/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/cae"
    } }
  }
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
    tester = { app = "app-one" }
  }
  expect_failures = [data.terraform_remote_state.foundation]
}

run "refuses_a_tester_of_an_unknown_app" {
  command = plan
  variables {
    tester = { app = "app-one" }
  }
  expect_failures = [var.tester]
}

run "refuses_a_tester_with_a_high_limit" {
  command = plan
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
    tester = { app = "app-one", day_usd = 21 }
  }
  expect_failures = [var.tester]
}

run "one_feature_on_another_model" {
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a", "b"] } }
    models = { default = "m", by_feature = { b = "n" } }
  }
  assert {
    condition     = local.environment.ANTHROPIC_MODEL == "m" && jsondecode(local.environment.GATEWAY_MODELS) == { b = "n" }
    error_message = "One feature must be able to use another model while the rest keep the default."
  }
  assert {
    condition     = length(azurerm_role_assignment.foundry) == 0 && !contains(keys(local.environment), "FOUNDRY_ENDPOINT")
    error_message = "Without a Foundry model the gateway gets no access to Foundry."
  }
  assert {
    condition     = length(data.terraform_remote_state.gcp) == 0 && !contains(keys(local.environment), "GOOGLE_PROJECT_ID")
    error_message = "Without a Google model the gateway does not need gcp/."
  }
}

run "models_a_person_may_pick" {
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
    models = { default = "m", choices = ["m", "openai/n"] }
  }
  assert {
    condition     = jsondecode(local.environment.GATEWAY_CHOICES) == ["m", "openai/n"] && !contains(keys(local.environment), "GATEWAY_MODELS")
    error_message = "The service must get the choices in their order."
  }
}

run "refuses_a_choice_twice" {
  command = plan
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
    models = { default = "m", choices = ["m", "m"] }
  }
  expect_failures = [var.models]
}

run "a_model_in_foundry" {
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a", "b"] } }
    models = { default = "m", by_feature = { b = "foundry/n" } }
  }
  assert {
    condition     = local.environment.FOUNDRY_ENDPOINT == "https://a.openai.azure.com" && jsondecode(local.environment.GATEWAY_MODELS) == { b = "foundry/n" }
    error_message = "The service must be told where Foundry is."
  }
  assert {
    condition     = azurerm_role_assignment.foundry[0].principal_id == "00000000-0000-4000-8000-000000000022" && endswith(azurerm_role_assignment.foundry[0].scope, "/accounts/a") && endswith(azurerm_role_assignment.foundry[0].role_definition_id, "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd")
    error_message = "The gateway's identity may call that one account's models, and nothing more."
  }
}

run "a_foundry_model_that_is_not_deployed" {
  command = plan
  variables {
    models = { default = "foundry/missing" }
  }
  expect_failures = [data.terraform_remote_state.foundry]
}

run "a_model_at_google" {
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a", "b"] } }
    models = { default = "m", by_feature = { b = "google/n" } }
  }
  assert {
    condition     = local.environment.GOOGLE_PROJECT_ID == "project-a" && local.environment.GOOGLE_WIF_AUDIENCE == "api://google-audience" && endswith(local.environment.GOOGLE_WIF_PROVIDER, "/providers/entra") && startswith(local.environment.GOOGLE_SERVICE_ACCOUNT, "gateway@")
    error_message = "The service must be told how to sign in to Google."
  }
}

run "a_google_model_before_gcp_is_ready" {
  command = plan
  override_data {
    target = data.terraform_remote_state.gcp
    values = { outputs = { gemini = null } }
  }
  variables {
    models = { default = "google/n" }
  }
  expect_failures = [data.terraform_remote_state.gcp]
}

run "a_model_from_an_unknown_lab" {
  command = plan
  variables {
    models = { default = "other/x" }
  }
  expect_failures = [var.models]
}

run "refuses_a_model_for_a_feature_no_app_has" {
  command = plan
  variables {
    apps   = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
    models = { default = "m", by_feature = { other = "n" } }
  }
  expect_failures = [var.models]
}

run "refuses_an_app_that_is_not_traced" {
  command = plan
  variables {
    apps = { other = { app_id = "TEAMID1234.com.example.one", models = ["a"] } }
  }
  expect_failures = [var.apps]
}

run "refuses_an_app_without_its_team" {
  command = plan
  variables {
    apps = { app-one = { app_id = "com.example.one", models = ["a"] } }
  }
  expect_failures = [var.apps]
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

run "refuses_a_model_name_the_service_refuses" {
  command = plan
  variables {
    apps = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["My_Model"] } }
  }
  expect_failures = [var.apps]
}

run "refuses_one_identity_for_two_apps" {
  command = plan
  variables {
    apps = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["a"] }, app-two = { app_id = "TEAMID1234.com.example.one", models = ["b"] } }
  }
  expect_failures = [var.apps]
}

run "refuses_a_limit_of_nothing" {
  command = plan
  variables {
    limits = { new_installs_per_day = 0 }
  }
  expect_failures = [var.limits]
}

run "refuses_two_spend_tables" {
  command = plan
  variables {
    spend_tables = ["spend", "devices"]
  }
  expect_failures = [var.spend_tables]
}

run "speech_needs_its_own_account" {
  command = plan
  variables {
    apps         = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["daily-drill-coach"] } }
    drill_speech = { app = "app-one" }
  }
  expect_failures = [data.terraform_remote_state.gcp]
}

run "voice_uses_separate_bounded_allowance_even_without_google_text_models" {
  command = plan
  variables {
    apps         = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["daily-drill-coach"] } }
    drill_speech = { app = "app-one" }
  }
  override_data {
    target = data.terraform_remote_state.gcp
    values = { outputs = {
      speech_account = "111111111111111111111"
      gemini = {
        project_id       = "project-a"
        token_scope      = "api://google-audience/.default"
        provider         = "projects/1/locations/global/workloadIdentityPools/pool/providers/entra"
        service_accounts = { ai-gateway = "gateway@project-a.iam.gserviceaccount.com" }
      }
    } }
  }
  assert {
    condition = (
      local.environment.DRILL_SPEECH_LIMIT == "900000" &&
      local.environment.DRILL_SPEECH_APP == "app-one" &&
      local.environment.DRILL_SPEECH_AUDIENCE == "api://google-audience" &&
      local.environment.DRILL_SPEECH_ACCOUNT == "111111111111111111111" &&
      startswith(local.environment.DRILL_SPEECH_PROVIDER, "//iam.googleapis.com/projects/") &&
      !can(local.environment.DRILL_OPENAI_VOICE_MONTH_USD) &&
      !can(local.environment.GOOGLE_SERVICE_ACCOUNT)
    )
    error_message = "Only the speech route gets those settings."
  }
}

run "rejects_a_higher_speech_limit" {
  command = plan
  variables {
    apps         = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["daily-drill-coach"] } }
    drill_speech = { app = "app-one", limit = 900001 }
  }
  expect_failures = [var.drill_speech]
}

run "paid_voice_needs_a_separate_budget" {
  command = plan
  variables {
    apps         = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["daily-drill-coach"] } }
    drill_speech = { app = "app-one", openai_voice_month_usd = 1 }
  }
  override_data {
    target = data.terraform_remote_state.gcp
    values = { outputs = {
      speech_account = "111111111111111111111"
      gemini = {
        project_id       = "project-a"
        token_scope      = "api://google-audience/.default"
        provider         = "projects/1/locations/global/workloadIdentityPools/pool/providers/entra"
        service_accounts = { ai-gateway = "gateway@project-a.iam.gserviceaccount.com" }
      }
    } }
  }
  assert {
    condition = (
      local.environment.DRILL_OPENAI_VOICE_MONTH_USD == "1" &&
      local.environment.DRILL_SPEECH_LIMIT == "900000"
    )
    error_message = "Enabling the optional voice should leave the free allowance alone."
  }
}

run "rejects_negative_paid_voice_budget" {
  command = plan
  variables {
    apps         = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["daily-drill-coach"] } }
    drill_speech = { app = "app-one", openai_voice_month_usd = -1 }
  }
  expect_failures = [var.drill_speech]
}

run "rejects_fractional_paid_voice_budget" {
  command = plan
  variables {
    apps         = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["daily-drill-coach"] } }
    drill_speech = { app = "app-one", openai_voice_month_usd = 0.5 }
  }
  expect_failures = [var.drill_speech]
}

run "rejects_excessive_paid_voice_budget" {
  command = plan
  variables {
    apps         = { app-one = { app_id = "TEAMID1234.com.example.one", models = ["daily-drill-coach"] } }
    drill_speech = { app = "app-one", openai_voice_month_usd = 2001 }
  }
  expect_failures = [var.drill_speech]
}
