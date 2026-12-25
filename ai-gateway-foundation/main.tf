# The part of the personal AI gateway that must outlive every rebuild: who it is.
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
