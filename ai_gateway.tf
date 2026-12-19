# Unity Gateway: Anthropic provider service plus a model service that routes to it.
# The Anthropic key is read from a Databricks secret, never written into code or state.

resource "databricks_ai_gateway_model_provider_service" "anthropic_direct" {
  parent                    = "schemas/${var.gateway_catalog}.${var.gateway_schema}"
  model_provider_service_id = "anthropic_direct"

  config = {
    provider_type     = "EXTERNAL_MODEL_PROVIDER_TYPE_ANTHROPIC"
    allow_all_targets = false
    anthropic = {
      direct = {
        api_key = {
          secret_reference = {
            name = var.anthropic_secret_name # UC secret reference: secrets/<catalog>.<schema>.<name>
          }
        }
      }
    }
    targets = [for m in var.gateway_models : {
      model            = m
      native_api_types = ["anthropic/v1/messages"]
    }]
  }
}

resource "databricks_ai_gateway_model_service" "anthropic_gateway" {
  parent           = "schemas/${var.gateway_catalog}.${var.gateway_schema}"
  model_service_id = "anthropic_gateway"
  comment          = "Claude via Databricks AI Gateway, routed to Anthropic direct"

  config = {
    routing = {
      destinations = [{
        name             = "claude-sonnet"
        destination_type = "DESTINATION_TYPE_EXTERNAL_FOUNDATION_MODEL"
        external_model_config = {
          model_provider_service = databricks_ai_gateway_model_provider_service.anthropic_direct.name
          target = {
            model            = "claude-sonnet-5-5"
            native_api_types = ["anthropic/v1/messages"]
          }
        }
      }]
    }
  }
}
