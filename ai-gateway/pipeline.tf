# What the ai-gateway workflow on GitHub may do in Azure: give this one app a new image. Who the workflow is
# comes from bootstrap/. The rights are here, because they are on things that are made here and rebuilt.
#
# Changing the app also means choosing what code runs with the gateway's identity. No smaller right exists,
# so what guards it is GitHub's side: only main, and only after you approve.

locals {
  pipeline_id = data.terraform_remote_state.bootstrap.outputs.code_pipeline_object_id
}

resource "azurerm_role_definition" "deploy" {
  name        = "${local.name}-deploy"
  scope       = local.resource_group_id
  description = "Put a new build in the gateway's container app. Managed by Terraform (ai-gateway/)."

  permissions {
    actions = [
      "Microsoft.App/containerApps/read",
      "Microsoft.App/containerApps/write",
      # Azure may ask for these two when an app that uses them is changed. Alone they allow nothing.
      "Microsoft.App/managedEnvironments/join/action",
      "Microsoft.ManagedIdentity/userAssignedIdentities/assign/action",
    ]
  }
}

# On these three and not on the resource group, so it cannot make another app.
resource "azurerm_role_assignment" "deploy" {
  for_each = {
    app         = azapi_resource.app.id
    environment = local.foundation.environment_id
    identity    = local.foundation.identity_id
  }

  scope              = each.value
  role_definition_id = azurerm_role_definition.deploy.role_definition_resource_id
  principal_id       = local.pipeline_id
  principal_type     = "ServicePrincipal"
}

# Azure answers "is the change done yet?" at the subscription, not at the app. This reads that answer only.
resource "azurerm_role_definition" "follow" {
  name        = "${local.name}-deploy-progress"
  scope       = "/subscriptions/${var.subscription_id}"
  description = "See whether a change to a container app has finished. Managed by Terraform (ai-gateway/)."

  permissions {
    actions = [
      "Microsoft.App/locations/containerappOperationResults/read",
      "Microsoft.App/locations/containerappOperationStatuses/read",
    ]
  }
}

resource "azurerm_role_assignment" "follow" {
  scope              = "/subscriptions/${var.subscription_id}"
  role_definition_id = azurerm_role_definition.follow.role_definition_resource_id
  principal_id       = local.pipeline_id
  principal_type     = "ServicePrincipal"
}
