# A new project for every build. Google never lets a deleted project's ID be used again and
# holds deleted sign-in pools for 30 days, so a fixed name could not be rebuilt.
resource "random_id" "suffix" {
  byte_length = 3
}

resource "google_project" "this" {
  count = var.existing_project_id == null ? 1 : 0

  name            = local.project_name
  project_id      = "${local.project_name}-${random_id.suffix.hex}"
  org_id          = var.org_id
  billing_account = var.billing_account

  # The provider refuses to delete projects unless told to. 'terraform destroy' must work here.
  deletion_policy = "DELETE"

  labels = local.labels
}

data "google_project" "existing" {
  count = var.existing_project_id == null ? 0 : 1

  project_id = var.existing_project_id
}

locals {
  project_id     = var.existing_project_id == null ? one(google_project.this[*].project_id) : var.existing_project_id
  project_number = var.existing_project_id == null ? one(google_project.this[*].number) : one(data.google_project.existing[*].number)

  settings     = jsondecode(file("${path.module}/../settings.json"))
  project_name = "${var.workload}-${local.settings.environment}"

  # Google calls them labels. The same set as the tags on Azure and Databricks.
  labels = merge(local.settings.tags, { workload = var.workload, env = local.settings.environment })

  apis = toset(concat(
    [
      # Gemini and the other AI services
      "aiplatform.googleapis.com",
      # The budget and the spend cap
      "billingbudgets.googleapis.com",
      # Keyless sign-in
      "cloudresourcemanager.googleapis.com",
      "iam.googleapis.com",
      "iamcredentials.googleapis.com",
      "sts.googleapis.com",
      # Reading the sign-in logs
      "logging.googleapis.com",
    ],
    # What the apps deploy to
    length(var.apps) == 0 ? [] : [
      "artifactregistry.googleapis.com",
      "run.googleapis.com",
      "secretmanager.googleapis.com",
      "storage.googleapis.com",
    ],
    tolist(var.extra_apis),
  ))
}

# Enabled here, not in the app repos, so app pipelines need no rights over project services.
resource "google_project_service" "this" {
  for_each = local.apis

  project            = local.project_id
  service            = each.value
  disable_on_destroy = false
}

# A service takes a little while to work after it is switched on. Everything else waits for this.
resource "time_sleep" "apis_ready" {
  create_duration = "60s"
  triggers        = { apis = join(",", local.apis) }

  depends_on = [google_project_service.this]
}
