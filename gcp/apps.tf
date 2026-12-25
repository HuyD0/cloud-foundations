# Three service accounts per app:
#   <app>-deploy  the pipeline on main: can change the app
#   <app>-plan    the pipeline on pull requests: read-only
#   <app>-run     what the app itself runs as: no roles here, the app repo grants them

locals {
  deploy_grants = merge([for name, app in var.apps : {
    for role in app.deploy_roles : "${name}:${role}" => { app = name, role = role }
  }]...)

  plan_grants = merge([for name, app in var.apps : {
    for role in app.plan_roles : "${name}:${role}" => { app = name, role = role }
  }]...)

  repo_access = "principalSet://iam.googleapis.com/${join("", google_iam_workload_identity_pool.github[*].name)}/attribute.repo_access"
}

resource "google_service_account" "deploy" {
  for_each = var.apps

  project      = local.project_id
  account_id   = "${each.key}-deploy"
  display_name = "${each.key}: GitHub Actions on main"

  depends_on = [time_sleep.apis_ready]
}

resource "google_service_account" "plan" {
  for_each = var.apps

  project      = local.project_id
  account_id   = "${each.key}-plan"
  display_name = "${each.key}: GitHub Actions on pull requests (read-only)"

  depends_on = [time_sleep.apis_ready]
}

resource "google_service_account" "run" {
  for_each = var.apps

  project      = local.project_id
  account_id   = "${each.key}-run"
  display_name = "${each.key}: runtime"

  depends_on = [time_sleep.apis_ready]
}

# --- Who can sign in as the pipelines ---

resource "google_service_account_iam_member" "deploy_github" {
  for_each = var.apps

  service_account_id = google_service_account.deploy[each.key].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "${local.repo_access}/${each.value.repository_id}-deploy"
}

resource "google_service_account_iam_member" "plan_github" {
  for_each = var.apps

  service_account_id = google_service_account.plan[each.key].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "${local.repo_access}/${each.value.repository_id}-plan"
}

# --- What the pipelines can do ---

resource "google_project_iam_member" "deploy" {
  for_each = local.deploy_grants

  project = local.project_id
  role    = each.value.role
  member  = google_service_account.deploy[each.value.app].member
}

resource "google_project_iam_member" "plan" {
  for_each = local.plan_grants

  project = local.project_id
  role    = each.value.role
  member  = google_service_account.plan[each.value.app].member
}

# Lets the pipeline deploy a service that runs as this app's own runtime account, and no other.
resource "google_service_account_iam_member" "deploy_acts_as_run" {
  for_each = var.apps

  service_account_id = google_service_account.run[each.key].name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deploy[each.key].member
}

# --- Each app's Terraform state: gs://<state bucket>/apps/<app>/ ---

resource "google_storage_bucket" "app_state" {
  count = length(var.apps) == 0 ? 0 : 1

  project  = local.project_id
  name     = "${local.project_id}-tfstate"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  # Lets 'terraform destroy' remove it with state still inside. Destroy the apps first.
  force_destroy = true

  versioning {
    enabled = true
  }

  depends_on = [time_sleep.apis_ready]
}

resource "google_storage_bucket_iam_member" "deploy_state" {
  for_each = var.apps

  bucket = google_storage_bucket.app_state[0].name
  role   = "roles/storage.objectUser"
  member = google_service_account.deploy[each.key].member

  condition {
    title      = "${each.key}-state-only"
    expression = "resource.name.startsWith('projects/_/buckets/${google_storage_bucket.app_state[0].name}/objects/apps/${each.key}/')"
  }
}

# Read-only, so pull requests must plan with -lock=false.
resource "google_storage_bucket_iam_member" "plan_state" {
  for_each = var.apps

  bucket = google_storage_bucket.app_state[0].name
  role   = "roles/storage.objectViewer"
  member = google_service_account.plan[each.key].member

  condition {
    title      = "${each.key}-state-only"
    expression = "resource.name.startsWith('projects/_/buckets/${google_storage_bucket.app_state[0].name}/objects/apps/${each.key}/')"
  }
}

# 'terraform init' lists the bucket, which a per-folder condition cannot allow.
# This shows object names across the bucket, not their contents.
resource "google_storage_bucket_iam_member" "deploy_list" {
  for_each = var.apps

  bucket = google_storage_bucket.app_state[0].name
  role   = "roles/storage.legacyBucketReader"
  member = google_service_account.deploy[each.key].member
}

resource "google_storage_bucket_iam_member" "plan_list" {
  for_each = var.apps

  bucket = google_storage_bucket.app_state[0].name
  role   = "roles/storage.legacyBucketReader"
  member = google_service_account.plan[each.key].member
}
