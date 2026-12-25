# The AI gateway (Databricks Unity Gateway). Two kinds of entry:
#   provider service  how to reach a provider and how to sign in to it. Apps cannot call it.
#   model service     what apps call, by a name that stays the same when the model is upgraded.
# Each app's own repo asks for EXECUTE on the model service it uses.

resource "databricks_ai_gateway_model_provider_service" "foundry" {
  parent                    = "schemas/${local.schema}"
  model_provider_service_id = "foundry_provider"
  comment                   = "OpenAI models on Microsoft Foundry. Signs in with a managed identity, no key."

  config = {
    provider_type     = "EXTERNAL_MODEL_PROVIDER_TYPE_AZURE_OPENAI"
    allow_all_targets = false
    targets           = [for service in var.model_services : { model = service.model, native_api_types = service.api_types }]
    azure_openai = {
      direct = {
        base_url           = local.platform.foundry.base_url
        service_credential = { name = "credentials/${local.platform.foundry.credential}" }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = length(setsubtract([for service in var.model_services : service.model], local.platform.foundry.models)) == 0
      error_message = "A model in model_services is not deployed. Add it to foundry/ first."
    }
  }
}

resource "databricks_ai_gateway_model_service" "model" {
  for_each = var.model_services

  parent           = "schemas/${local.schema}"
  model_service_id = each.key
  comment          = "${each.value.model} through Foundry. Managed by Terraform (databricks-gateway/)"

  config = {
    routing = {
      destinations = [{
        name             = "primary"
        destination_type = "DESTINATION_TYPE_EXTERNAL_FOUNDATION_MODEL"
        external_model_config = {
          model_provider_service = databricks_ai_gateway_model_provider_service.foundry.name
          target = {
            model            = each.value.model
            native_api_types = each.value.api_types
          }
        }
      }]
    }

    # Each app is counted on its own, so one that runs away cannot use up the others' share.
    rate_limits = [{
      key            = "RATE_LIMIT_KEY_USER_DEFAULT"
      renewal_period = "RATE_LIMIT_RENEWAL_PERIOD_MINUTE"
      requests       = var.requests_per_minute
    }]
  }
}

resource "databricks_entity_tag_assignment" "model_service" {
  for_each = databricks_ai_gateway_model_service.model

  entity_type = "model-services"
  entity_name = "${local.schema}.${each.value.model_service_id}"
  tag_key     = "provider"
  tag_value   = "foundry"
}
