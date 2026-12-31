# A separate identity for Cloud Text-to-Speech. Only the existing gateway can
# impersonate it. This does not change the model account or its spend cap.
variable "enable_drill_speech" {
  type        = bool
  default     = false
  nullable    = false
  description = "Turn on the speech API and the dedicated gateway identity after checking the free allowance."
  validation {
    condition     = !var.enable_drill_speech || contains(keys(var.azure_workloads), "ai-gateway")
    error_message = "Speech requires the existing ai-gateway Azure identity."
  }
}

locals {
  speech_enabled = var.enable_drill_speech && contains(keys(var.azure_workloads), "ai-gateway")
}

resource "google_project_service" "speech" {
  count = local.speech_enabled ? 1 : 0

  project            = local.project_id
  service            = "texttospeech.googleapis.com"
  disable_on_destroy = true
  lifecycle {
    precondition {
      condition     = !contains(var.extra_apis, "texttospeech.googleapis.com")
      error_message = "The speech API must have a single owner. Remove it from extra_apis first."
    }
  }
}

resource "google_service_account" "speech" {
  count = local.speech_enabled ? 1 : 0

  project      = local.project_id
  account_id   = "drill-speech"
  display_name = "Daily Drill read aloud"

  depends_on = [time_sleep.apis_ready]
}

# The x-goog-user-project header needs serviceusage.services.use. The account
# cannot enable APIs, change billing, or call Vertex AI models.
resource "google_project_iam_custom_role" "speech" {
  count = local.speech_enabled ? 1 : 0

  project     = local.project_id
  role_id     = "drillSpeechConsumer"
  title       = "Daily Drill speech consumer"
  permissions = ["serviceusage.services.use"]

  depends_on = [time_sleep.apis_ready]
}

resource "google_project_iam_member" "speech" {
  count = local.speech_enabled ? 1 : 0

  project = local.project_id
  role    = google_project_iam_custom_role.speech[0].name
  member  = google_service_account.speech[0].member
}

resource "google_service_account_iam_member" "speech" {
  count = local.speech_enabled ? 1 : 0

  service_account_id = google_service_account.speech[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.azure[0].name}/subject/${data.azuread_service_principal.azure["ai-gateway"].object_id}"
  depends_on         = [google_project_iam_member.speech, google_project_service.speech]
}

output "speech_account" {
  description = "Numeric service account ID used for speech only. No key is created."
  value       = one(google_service_account.speech[*].unique_id)
  depends_on  = [google_service_account_iam_member.speech]
}

resource "google_service_account_iam_member" "speech_gateway_app" {
  count              = local.speech_enabled ? length(data.azuread_service_principal.gateway_app) : 0
  service_account_id = google_service_account.speech[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/${google_iam_workload_identity_pool.azure[0].name}/subject/${data.azuread_service_principal.gateway_app[0].object_id}"
  depends_on         = [google_project_iam_member.speech, google_project_service.speech]
}
