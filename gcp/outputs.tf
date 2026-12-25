output "project_id" {
  description = "The project. Its ID changes on every rebuild."
  value       = local.project_id
}

output "gemini" {
  description = "What an Azure app needs to call Gemini. Null until azure_workloads is set."
  value = local.azure_link == 0 ? null : {
    project_id       = local.project_id
    token_scope      = "${azuread_application_identifier_uri.gcp_audience[0].identifier_uri}/.default"
    provider         = google_iam_workload_identity_pool_provider.azure[0].name
    service_accounts = { for name, sa in google_service_account.azure : name => sa.email }
  }
}

output "workload_identity_provider" {
  description = "Set as GCP_WORKLOAD_IDENTITY_PROVIDER in each app repo. Null while there are no apps."
  value       = one(google_iam_workload_identity_pool_provider.github[*].name)
}

output "apps" {
  description = "Per app: its service accounts, where its state goes and, if it calls Azure, who it signs in as."
  value = { for name, app in var.apps : name => {
    deploy_service_account  = google_service_account.deploy[name].email
    plan_service_account    = google_service_account.plan[name].email
    runtime_service_account = google_service_account.run[name].email
    state_bucket            = google_storage_bucket.app_state[0].name
    state_prefix            = "apps/${name}"
    azure_client_id         = app.calls_azure ? azuread_application.gcp_app[name].client_id : null
    azure_object_id         = app.calls_azure ? azuread_service_principal.gcp_app[name].object_id : null
  } }
}
