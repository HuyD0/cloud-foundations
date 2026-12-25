# Offline: the provider is mocked and databricks/'s values are made up.
mock_provider "databricks" {}

override_data {
  target = data.terraform_remote_state.databricks
  values = {
    outputs = {
      workspace_host  = "https://adb-1.1.azuredatabricks.net"
      gateway_catalog = "platform_dev"
      gateway_schema  = "ai_gateway"
      foundry         = { base_url = "https://aif.openai.azure.com", credential = "platform_dev_foundry", models = ["gpt-5.4-mini"] }
    }
  }
}

run "foundry_uses_no_key" {
  command = plan

  assert {
    condition     = databricks_ai_gateway_model_provider_service.foundry.config.azure_openai.direct.service_credential.name == "credentials/platform_dev_foundry" && databricks_ai_gateway_model_provider_service.foundry.config.azure_openai.direct.api_key == null
    error_message = "Foundry must be called with the managed identity."
  }
}

run "providers_offer_only_the_listed_models" {
  command = plan

  assert {
    condition     = toset([for t in databricks_ai_gateway_model_provider_service.foundry.config.targets : t.model]) == toset(["gpt-5.4-mini"]) && !databricks_ai_gateway_model_provider_service.foundry.config.allow_all_targets
    error_message = "A provider must route only to the models in model_services."
  }
}

run "every_model_service_has_a_limit" {
  command = plan

  assert {
    condition     = alltrue([for s in databricks_ai_gateway_model_service.model : s.config.rate_limits[0].requests == 60])
    error_message = "Every model service must have a limit."
  }
}

run "rejects_a_model_that_is_not_deployed" {
  command = plan

  variables {
    model_services = { gpt_big = { model = "not-deployed", api_types = ["openai/v1/responses"] } }
  }

  expect_failures = [databricks_ai_gateway_model_provider_service.foundry]
}

run "rejects_a_bad_name" {
  command = plan

  variables {
    model_services = { "GPT-Mini" = { model = "gpt-5.4-mini", api_types = ["openai/v1/responses"] } }
  }

  expect_failures = [var.model_services]
}
