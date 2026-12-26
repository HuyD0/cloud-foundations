# The part of the personal AI gateway that must outlive every rebuild: who it is, and its address.
# Anthropic and OpenAI are told by hand to trust this identity's object ID. Azure gives a new
# identity a new object ID, so destroying this folder breaks both until the console steps are redone.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  workload = "ai-gateway"
  name     = "${local.workload}-${local.settings.environment}-${local.settings.location}"
  tags     = merge(local.settings.tags, { workload = local.workload, env = local.settings.environment })
}

# No random ending, unlike the rebuilt folders: this one is meant to stay.
resource "azurerm_resource_group" "gateway" {
  name     = "rg-${local.name}"
  location = local.settings.location
  tags     = local.tags
}

# What the gateway runs as. It has no password or key: Azure hands its token to the container.
resource "azurerm_user_assigned_identity" "gateway" {
  name                = "id-${local.name}"
  resource_group_name = azurerm_resource_group.gateway.name
  location            = azurerm_resource_group.gateway.location
  tags                = local.tags
}

# Only a name for tokens to be addressed to. It has no secret, no sign-in page and no permissions.
# The gateway asks Azure for a token "for" this app, and each lab checks that this is what it got.
resource "azuread_application" "audience" {
  display_name     = "${local.name}-audience"
  sign_in_audience = "AzureADMyOrg"

  # Version 2 tokens come from the issuer the labs are told to trust, and carry this app's
  # client ID as the audience.
  api {
    requested_access_token_version = 2
  }

  lifecycle {
    ignore_changes = [identifier_uris] # set below, because it contains the client ID
  }
}

resource "azuread_application_identifier_uri" "audience" {
  application_id = azuread_application.audience.id
  identifier_uri = "api://${azuread_application.audience.client_id}"
}

# Azure refuses to issue a token for an app that has no service principal in the tenant.
resource "azuread_service_principal" "audience" {
  client_id = azuread_application.audience.client_id
}

# Where the gateway's container runs. Its address is made of the app's name and a name Azure gives this
# environment, and that address is built into the iPhone apps. A new environment would break them all.
#
# Express wakes from zero in about 7 seconds; the standard mode took 23 to 35. The azurerm provider
# has no setting for it (checked in 5.16.0), hence azapi. No log settings means no log destination.
resource "azapi_resource" "environment" {
  type      = "Microsoft.App/managedEnvironments@2026-07-01"
  name      = "cae-${local.name}"
  parent_id = azurerm_resource_group.gateway.id
  location  = local.settings.location
  tags      = local.tags

  body = {
    properties = {
      environmentMode = "Express"
    }
  }
}
