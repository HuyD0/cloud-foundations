# The gateway's second way in: the owner, from a computer, to test what the apps' models answer. The phones do
# not use it. Azure signs a person in and issues a token for this app; the service checks it (service/tester.py)
# and allows one app's models, with a daily limit of their own. Whether the service listens to it at all is
# decided in ai-gateway/ (variable "tester"), and it is off until that is set.
#
# A second app registration, because the first one is what Anthropic, OpenAI and Google trust.

data "azuread_client_config" "me" {}

# Microsoft's own list of its apps' IDs. The Azure CLI is one of them.
data "azuread_application_published_app_ids" "microsoft" {}

locals {
  tester = {
    scope = "Gateway.Test"
    role  = "Gateway.Tester"
    # Both need an ID that never changes. These are worked out from their names.
    scope_id = uuidv5("url", "https://${local.name}/scopes/Gateway.Test")
    role_id  = uuidv5("url", "https://${local.name}/roles/Gateway.Tester")
    # The only program that may ask for a token: "az account get-access-token".
    client_id = data.azuread_application_published_app_ids.microsoft.result["MicrosoftAzureCli"]
  }
}

# It has no secret and no sign-in page.
resource "azuread_application" "tester" {
  display_name     = "${local.name}-tester"
  sign_in_audience = "AzureADMyOrg"

  # The service accepts version 2 tokens only.
  api {
    requested_access_token_version = 2

    # What a program may do for the person who signed in (delegation).
    oauth2_permission_scope {
      id                         = local.tester.scope_id
      value                      = local.tester.scope
      type                       = "Admin"
      enabled                    = true
      admin_consent_display_name = "Test the AI gateway"
      admin_consent_description  = "Call the AI gateway's models as the signed-in person, within the tester's spending limit."
    }
  }

  # Who may do it. A token holds this only for a person it was given to.
  app_role {
    id                   = local.tester.role_id
    value                = local.tester.role
    display_name         = "Gateway tester"
    description          = "May call the AI gateway's models from a computer."
    allowed_member_types = ["User"]
    enabled              = true
  }

  lifecycle {
    ignore_changes = [identifier_uris] # set below, because it contains the client ID
  }
}

resource "azuread_application_identifier_uri" "tester" {
  application_id = azuread_application.tester.id
  identifier_uri = "api://${azuread_application.tester.client_id}"
}

# Azure issues no token to a person who was not given the role. A Global Administrator is the exception,
# so the service checks the role as well.
resource "azuread_service_principal" "tester" {
  client_id                    = azuread_application.tester.client_id
  app_role_assignment_required = true
}

# With assignment required nobody can consent for themselves. This is the consent, for the Azure CLI only.
resource "azuread_application_pre_authorized" "azure_cli" {
  application_id       = azuread_application.tester.id
  authorized_client_id = local.tester.client_id
  permission_ids       = [local.tester.scope_id]
}

# You: whoever deploys this first. A later deploy by someone else leaves it with you.
resource "azuread_app_role_assignment" "tester" {
  app_role_id         = local.tester.role_id
  principal_object_id = data.azuread_client_config.me.object_id
  resource_object_id  = azuread_service_principal.tester.object_id

  lifecycle {
    ignore_changes = [principal_object_id]
  }
}
