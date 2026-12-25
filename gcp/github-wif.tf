# Keyless sign-in for GitHub Actions. Only the repos in var.apps are trusted, by numeric ID:
# a repo name can be taken over after a rename or delete, an ID cannot.

resource "google_iam_workload_identity_pool" "github" {
  count = length(var.apps) == 0 ? 0 : 1

  project                   = local.project_id
  workload_identity_pool_id = "github-actions-${random_id.suffix.hex}"
  display_name              = "GitHub Actions"

  depends_on = [time_sleep.apis_ready]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  count = length(var.apps) == 0 ? 0 : 1

  project                            = local.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github[0].workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub OIDC"

  attribute_condition = "assertion.repository_id in [${join(", ", [for app in var.apps : "'${app.repository_id}'"])}]"

  # repo_access is "<repo ID>-deploy" for a push to main or a manual run on main, and
  # "<repo ID>-plan" for everything else, including pull requests.
  attribute_mapping = {
    "google.subject"        = "assertion.sub"
    "attribute.repo_access" = "assertion.repository_id + (assertion.ref == 'refs/heads/main' && assertion.event_name in ['push', 'workflow_dispatch'] ? '-deploy' : '-plan')"
  }

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}
