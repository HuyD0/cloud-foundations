# The other direction: GCP apps with calls_azure = true can sign in to Azure with no stored key.
# They start with no Azure access. Grant roles next to the resource being called.

locals {
  apps_calling_azure = { for name, app in var.apps : name => app if app.calls_azure }
}

resource "azuread_application" "gcp_app" {
  for_each = local.apps_calling_azure

  display_name     = "gcp-${each.key}-${local.settings.environment}"
  sign_in_audience = "AzureADMyOrg"
}

resource "azuread_service_principal" "gcp_app" {
  for_each = local.apps_calling_azure

  client_id = azuread_application.gcp_app[each.key].client_id
}

resource "azuread_application_federated_identity_credential" "gcp_app" {
  for_each = local.apps_calling_azure

  application_id = azuread_application.gcp_app[each.key].id
  display_name   = "gcp-${each.key}"
  audiences      = ["api://AzureADTokenExchange"]
  issuer         = "https://accounts.google.com"
  subject        = google_service_account.run[each.key].unique_id
}
