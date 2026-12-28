# Offline: both providers are mocked.
mock_provider "azurerm" {
  mock_resource "azurerm_resource_group" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg" }
  }
  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id"
      client_id    = "00000000-0000-4000-8000-000000000021"
      principal_id = "00000000-0000-4000-8000-000000000022"
    }
  }
  mock_resource "azurerm_log_analytics_workspace" {
    defaults = { workspace_id = "00000000-0000-4000-8000-000000000041" }
  }
}
mock_provider "azuread" {
  mock_resource "azuread_application" {
    defaults = { id = "/applications/00000000-0000-4000-8000-000000000030", client_id = "00000000-0000-4000-8000-000000000031" }
  }
}

# The Azure CLI's ID is made up here. The real one comes from Microsoft's list.
override_data {
  target = data.azuread_application_published_app_ids.microsoft
  values = { result = { MicrosoftAzureCli = "55555555-5555-5555-5555-555555555555" } }
}
override_data {
  target = data.azuread_client_config.me
  values = { object_id = "66666666-6666-6666-6666-666666666666" }
}
override_resource {
  target = azuread_application.tester
  values = { id = "/applications/77777777-7777-7777-7777-777777777777", client_id = "88888888-8888-8888-8888-888888888888" }
}
override_resource {
  target = azuread_service_principal.tester
  values = { object_id = "99999999-9999-9999-9999-999999999999" }
}

mock_provider "azapi" {}

variables {
  subscription_id = "00000000-0000-0000-0000-000000000000"
  tenant_id       = "00000000-0000-4000-8000-000000000001"
}

run "names_stay_the_same" {
  assert {
    condition     = azurerm_resource_group.gateway.name == "rg-ai-gateway-dev-eastus2" && azurerm_user_assigned_identity.gateway.name == "id-ai-gateway-dev-eastus2"
    error_message = "These are permanent, so their names carry no random ending."
  }
}

run "the_audience_is_version_2" {
  assert {
    condition     = azuread_application.audience.api[0].requested_access_token_version == 2 && azuread_application_identifier_uri.audience.identifier_uri == "api://00000000-0000-4000-8000-000000000031"
    error_message = "The labs trust version 2 tokens addressed to api://<the audience's client ID>."
  }
  assert {
    condition     = length(azuread_application.audience.password) == 0
    error_message = "The audience must have no secret."
  }
}

run "what_the_labs_are_given" {
  assert {
    condition     = output.issuer_url == "https://login.microsoftonline.com/00000000-0000-4000-8000-000000000001/v2.0" && output.identity_object_id == "00000000-0000-4000-8000-000000000022" && output.audience_client_id == "00000000-0000-4000-8000-000000000031"
    error_message = "The console steps rely on these outputs."
  }
}

run "the_environment_is_kept_here" {
  assert {
    condition     = azapi_resource.environment.body.properties.environmentMode == "Express" && azapi_resource.environment.name == "cae-ai-gateway-dev-eastus2"
    error_message = "The environment must be express and keep its name."
  }
}

run "logs_are_kept_and_stay_free" {
  assert {
    condition     = azapi_resource.environment.body.properties.appLogsConfiguration.logAnalyticsConfiguration.customerId == "00000000-0000-4000-8000-000000000041"
    error_message = "The environment must send its logs to the workspace made here."
  }
  assert {
    condition     = azurerm_log_analytics_workspace.gateway.retention_in_days == 30 && (azurerm_log_analytics_workspace.gateway.daily_quota_gb + 0.05) * 31 < 5
    error_message = "Logs are kept 30 days, and a month of them must fit in the 5 GB Azure gives free, together with the 0.05 GB a day app-hosting/ may use."
  }
}

run "the_tester_has_its_own_registration" {
  assert {
    condition     = output.tester.audience == "88888888-8888-8888-8888-888888888888" && output.tester.audience != output.audience_client_id
    error_message = "A tester's token must not be addressed to the app the labs trust."
  }
  assert {
    condition     = length(azuread_application.tester.password) == 0 && azuread_application.tester.sign_in_audience == "AzureADMyOrg" && azuread_application.tester.api[0].requested_access_token_version == 2
    error_message = "No secret, this tenant only, version 2 tokens."
  }
  assert {
    condition     = output.tester_token_scope == "api://88888888-8888-8888-8888-888888888888/.default"
    error_message = "This is what az is asked for."
  }
}

run "a_tenant_id_typed_in_capitals" {
  command = plan
  variables {
    tenant_id = "ABCDABCD-ABCD-ABCD-ABCD-ABCDABCDABCD"
  }
  assert {
    condition     = output.tester.tenant_id == "abcdabcd-abcd-abcd-abcd-abcdabcdabcd"
    error_message = "The service compares it with a token's, which is in small letters."
  }
}

run "only_the_owner_and_only_the_azure_cli" {
  assert {
    condition     = azuread_service_principal.tester.app_role_assignment_required && azuread_app_role_assignment.tester.principal_object_id == "66666666-6666-6666-6666-666666666666" && azuread_app_role_assignment.tester.app_role_id == one(azuread_application.tester.app_role).id
    error_message = "The role is needed for a token, and goes to whoever deploys this folder."
  }
  assert {
    condition     = one(azuread_application.tester.app_role).allowed_member_types == toset(["User"])
    error_message = "The role is for people, not for programs."
  }
  assert {
    condition     = azuread_application_pre_authorized.azure_cli.authorized_client_id == "55555555-5555-5555-5555-555555555555" && azuread_application_pre_authorized.azure_cli.permission_ids == toset([one(azuread_application.tester.api[0].oauth2_permission_scope).id]) && output.tester.client_id == "55555555-5555-5555-5555-555555555555"
    error_message = "Only the Azure CLI may ask for the token, for this one permission."
  }
}
