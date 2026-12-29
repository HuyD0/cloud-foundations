# Lets named Azure managed identities call Gemini with no stored key. Both halves of the link
# are here, Entra's and Google's, so one apply builds it and one destroy removes it.

# The only permission a normal Gemini call needs. Google's ready-made role for this,
# roles/aiplatform.user, carries hundreds of others.
resource "google_project_iam_custom_role" "gemini_caller" {
  project     = local.project_id
  role_id     = "geminiCaller"
  title       = "Gemini caller"
  description = "Call models. Cannot create, change or delete anything."
  permissions = ["aiplatform.endpoints.predict"]

  depends_on = [time_sleep.apis_ready]
}

locals {
  gateway_application = var.gateway_application
  azure_link          = length(var.azure_workloads) > 0 ? 1 : 0

  azure_grants = merge([for name, w in var.azure_workloads : {
    for role in w.roles : "${name}:${role}" => { workload = name, role = role }
  }]...)
}

# --- Azure's half: who the caller is, and an app that names who the token is for ---

data "azuread_client_config" "current" {}

# Looked up by name on every run, so rebuilding the identity needs no copied IDs.
data "azuread_service_principal" "azure" {
  for_each = var.azure_workloads

  display_name = each.value.identity_name

  lifecycle {
    postcondition {
      condition     = self.type == "ManagedIdentity"
      error_message = "${each.value.identity_name} is not a managed identity."
    }
  }
}

resource "azuread_application" "gcp_audience" {
  count = local.azure_link

  display_name     = "gcp-workload-audience-${local.settings.environment}"
  sign_in_audience = "AzureADMyOrg"

  # Version 2 tokens carry this app's client ID as the audience, which Google checks.
  api {
    requested_access_token_version = 2
  }

  lifecycle {
    ignore_changes = [identifier_uris] # set below, because it contains the client ID
  }
}

resource "azuread_application_identifier_uri" "gcp_audience" {
  count = local.azure_link

  application_id = azuread_application.gcp_audience[0].id
  identifier_uri = "api://${azuread_application.gcp_audience[0].client_id}"
}

resource "azuread_service_principal" "gcp_audience" {
  count = local.azure_link

  client_id = azuread_application.gcp_audience[0].client_id
}

# --- Google's half ---

# Kept apart from the GitHub pool, so a mistake in one cannot let in callers from the other.
resource "google_iam_workload_identity_pool" "azure" {
  count = local.azure_link

  project                   = local.project_id
  workload_identity_pool_id = "azure-workloads-${random_id.suffix.hex}"
  display_name              = "Azure workloads"

  depends_on = [time_sleep.apis_ready]
}

resource "google_iam_workload_identity_pool_provider" "azure" {
  count = local.azure_link

  project                            = local.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.azure[0].workload_identity_pool_id
  workload_identity_pool_provider_id = "entra-oidc"
  display_name                       = "Microsoft Entra"

  attribute_condition = "assertion.sub in [${join(", ", [for w in concat(values(data.azuread_service_principal.azure), data.azuread_service_principal.gateway_app) : "'${w.object_id}'"])}]"
  attribute_mapping   = { "google.subject" = "assertion.sub" }

  oidc {
    issuer_uri        = "https://login.microsoftonline.com/${data.azuread_client_config.current.tenant_id}/v2.0"
    allowed_audiences = [azuread_application.gcp_audience[0].client_id]
  }
}

resource "google_service_account" "azure" {
  for_each = var.azure_workloads

  project      = local.project_id
  account_id   = "${each.key}-azure"
  display_name = "${each.key}: called from Azure"

  depends_on = [time_sleep.apis_ready]
}

resource "google_service_account_iam_member" "azure" {
  for_each = var.azure_workloads

  service_account_id = google_service_account.azure[each.key].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.azure[0].name}/subject/${data.azuread_service_principal.azure[each.key].object_id}"
}

# Waits for the spend cap, so no app can call a model before spending is limited.
resource "google_project_iam_member" "azure_gemini" {
  for_each = var.azure_workloads

  project = local.project_id
  role    = google_project_iam_custom_role.gemini_caller.name
  member  = google_service_account.azure[each.key].member

  depends_on = [terraform_data.gemini_spend_cap]
}

# Extra roles, if any.
resource "google_project_iam_member" "azure" {
  for_each = local.azure_grants

  project = local.project_id
  role    = each.value.role
  member  = google_service_account.azure[each.value.workload].member

  depends_on = [terraform_data.gemini_spend_cap]
}

# Keep the existing ManagedIdentity lookup strict, even when a second caller is on.
data "azuread_service_principal" "gateway_app" {
  count        = local.gateway_application == null ? 0 : 1
  display_name = local.gateway_application.name
  lifecycle {
    postcondition {
      condition     = self.type == "Application" && self.object_id == local.gateway_application.object_id
      error_message = "The named application must match the approved enterprise application object."
    }
  }
}

resource "google_service_account_iam_member" "gateway_app" {
  count              = length(data.azuread_service_principal.gateway_app)
  service_account_id = google_service_account.azure["ai-gateway"].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.azure[0].name}/subject/${data.azuread_service_principal.gateway_app[0].object_id}"
  depends_on         = [terraform_data.gemini_spend_cap]
}
