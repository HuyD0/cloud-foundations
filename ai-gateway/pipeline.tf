# What the ai-gateway workflow on GitHub may do in Azure: give this one app a new image. Who the workflow is
# and what its two roles contain comes from bootstrap/, so nothing that is deployed here can widen them.
# They are given out here, because they are on things that are made here and rebuilt.
#
# Changing the app also means choosing what code runs with the gateway's identity. No smaller right exists,
# so what guards it is GitHub's side: only main, and only after you approve.

locals {
  code_pipeline = data.terraform_remote_state.bootstrap.outputs.code_pipeline
}

# On these three and not on the resource group, so it cannot make another app.
resource "azurerm_role_assignment" "deploy" {
  for_each = {
    app         = azapi_resource.app.id
    environment = local.foundation.environment_id
    identity    = local.foundation.identity_id
  }

  scope              = each.value
  role_definition_id = local.code_pipeline.deploy_role_id
  principal_id       = local.code_pipeline.object_id
  principal_type     = "ServicePrincipal"
}

# Azure answers "is the change done yet?" at the subscription, not at the app. This reads that answer only.
resource "azurerm_role_assignment" "follow" {
  scope              = "/subscriptions/${var.subscription_id}"
  role_definition_id = local.code_pipeline.follow_role_id
  principal_id       = local.code_pipeline.object_id
  principal_type     = "ServicePrincipal"
}
