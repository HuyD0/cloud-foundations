# Offline tests: every cloud is mocked, nothing is created. Run with: terraform test

mock_provider "google" {}

mock_provider "google" {
  alias = "billing"
}

mock_provider "azuread" {
  mock_data "azuread_client_config" {
    defaults = { tenant_id = "00000000-0000-4000-8000-000000000001" }
  }
  mock_data "azuread_service_principal" {
    defaults = {
      object_id = "00000000-0000-4000-8000-000000000003"
      type      = "ManagedIdentity"
    }
  }
}

# A fixed project, because a new project's ID is not known until it is created.
variables {
  billing_account     = "012345-6789AB-CDEF01"
  existing_project_id = "example-project"
  apps = {
    app-one = { repository_id = "111", calls_azure = true }
    app-two = { repository_id = "222" }
  }
}

run "trusts_only_listed_repos" {
  command = plan

  assert {
    condition     = google_iam_workload_identity_pool_provider.github[0].attribute_condition == "assertion.repository_id in ['111', '222']"
    error_message = "Only the listed repo IDs may sign in."
  }
}

run "state_access_is_per_app" {
  command = plan

  assert {
    condition     = google_storage_bucket_iam_member.deploy_state["app-one"].condition[0].expression == "resource.name.startsWith('projects/_/buckets/example-project-tfstate/objects/apps/app-one/')"
    error_message = "A deploy pipeline may only write its own app's state."
  }
  assert {
    condition     = google_storage_bucket_iam_member.plan_state["app-one"].role == "roles/storage.objectViewer"
    error_message = "Pull requests must not be able to write state."
  }
}

run "rejects_owner" {
  command = plan

  variables {
    apps = { app-one = { repository_id = "111", deploy_roles = ["roles/owner"] } }
  }

  expect_failures = [var.apps]
}

run "rejects_project_wide_storage" {
  command = plan

  variables {
    apps = { app-one = { repository_id = "111", deploy_roles = ["roles/storage.admin"] } }
  }

  expect_failures = [var.apps]
}

run "rejects_write_role_for_pull_requests" {
  command = plan

  variables {
    apps = { app-one = { repository_id = "111", plan_roles = ["roles/run.admin"] } }
  }

  expect_failures = [var.apps]
}

run "rejects_repo_name_as_id" {
  command = plan

  variables {
    apps = { app-one = { repository_id = "HuyD0/app" } }
  }

  expect_failures = [var.apps]
}

run "rejects_shared_repo" {
  command = plan

  variables {
    apps = {
      app-one = { repository_id = "111" }
      app-two = { repository_id = "111" }
    }
  }

  expect_failures = [var.apps]
}

run "ai_only_without_apps" {
  command = plan

  variables {
    apps = {}
  }

  assert {
    condition     = contains(keys(google_project_service.this), "aiplatform.googleapis.com") && !contains(keys(google_project_service.this), "run.googleapis.com")
    error_message = "With no apps, only the AI and sign-in APIs should be on."
  }
  assert {
    condition     = length(google_iam_workload_identity_pool.github) == 0 && length(google_service_account.deploy) == 0
    error_message = "With no apps, GitHub should not be trusted."
  }
}

run "extra_services_can_be_added" {
  command = plan

  variables {
    apps       = {}
    extra_apis = ["bigquery.googleapis.com"]
  }

  assert {
    condition     = contains(keys(google_project_service.this), "bigquery.googleapis.com") && contains(keys(google_project_service.this), "aiplatform.googleapis.com")
    error_message = "extra_apis should add to the standard list, not replace it."
  }
}

run "only_chosen_apps_reach_azure" {
  command = plan

  assert {
    condition     = keys(azuread_application_federated_identity_credential.gcp_app) == ["app-one"]
    error_message = "Only apps with calls_azure = true should get an Azure identity."
  }
}
