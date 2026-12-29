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
}

run "creates_a_project_that_can_be_destroyed" {
  command = plan

  variables {
    existing_project_id = null
  }

  assert {
    condition     = google_project.this[0].deletion_policy == "DELETE"
    error_message = "'terraform destroy' must be able to delete the project."
  }
  assert {
    condition     = google_project.this[0].name == "ai-platform-dev" && google_project.this[0].labels["cost_center"] == "personal"
    error_message = "The project must follow the shared names and labels."
  }
}

run "spending_is_always_limited" {
  command = plan

  assert {
    condition     = google_billing_budget.monthly.amount[0].specified_amount[0].units == "20"
    error_message = "The project must always have a budget."
  }
  assert {
    condition     = terraform_data.gemini_spend_cap.input.amount == "15"
    error_message = "Model calls must always have a spend cap."
  }
}

run "rejects_a_cap_above_the_budget" {
  command = plan

  variables {
    gemini_monthly_cap = 50
  }

  expect_failures = [var.gemini_monthly_cap]
}

run "azure_link_is_off_by_default" {
  command = plan

  assert {
    condition     = length(google_iam_workload_identity_pool.azure) == 0 && length(azuread_application.gcp_audience) == 0
    error_message = "The link must create nothing until azure_workloads is set."
  }
}

run "listed_identity_can_only_call_models" {
  command = plan

  variables {
    azure_workloads = { ai-gateway = { identity_name = "id-ai-gateway-dev-eastus2" } }
  }

  assert {
    condition     = google_iam_workload_identity_pool_provider.azure[0].attribute_condition == "assertion.sub in ['00000000-0000-4000-8000-000000000003']"
    error_message = "Only the listed managed identity may sign in."
  }
  assert {
    condition     = google_project_iam_custom_role.gemini_caller.permissions == toset(["aiplatform.endpoints.predict"])
    error_message = "The Gemini role must hold only the permission to call models."
  }
  assert {
    condition     = length(google_project_iam_member.azure_gemini) == 1 && length(google_project_iam_member.azure) == 0
    error_message = "A workload with no extra roles should get only the Gemini role."
  }
}

run "rejects_an_app_with_the_same_name" {
  command = plan

  variables {
    azure_workloads = { ai-gateway = { identity_name = "id-ai-gateway-dev-eastus2" } }
  }

  override_data {
    target = data.azuread_service_principal.azure
    values = {
      object_id = "00000000-0000-4000-8000-000000000004"
      type      = "Application"
    }
  }

  expect_failures = [data.azuread_service_principal.azure]
}

run "rejects_other_azure_roles" {
  command = plan

  variables {
    azure_workloads = { ai-gateway = { identity_name = "id-ai-gateway-dev-eastus2", roles = ["roles/storage.admin"] } }
  }

  expect_failures = [var.azure_workloads]
}

run "no_speech_identity_by_default" {
  command = plan
  assert {
    condition     = length(google_project_service.speech) == 0 && length(google_service_account.speech) == 0
    error_message = "Speech must not be enabled implicitly."
  }
}

run "speech_requires_the_gateway" {
  command = plan
  variables {
    enable_drill_speech = true
  }
  expect_failures = [var.enable_drill_speech]
}

run "speech_is_separate_from_model_access" {
  command = plan
  variables {
    azure_workloads     = { ai-gateway = { identity_name = "id-ai-gateway-dev-eastus2" } }
    enable_drill_speech = true
  }
  assert {
    condition = (
      google_project_service.speech[0].service == "texttospeech.googleapis.com" &&
      google_service_account.speech[0].account_id == "drill-speech" &&
      google_service_account_iam_member.speech[0].role == "roles/iam.workloadIdentityUser" &&
      toset(google_project_iam_custom_role.speech[0].permissions) == toset(["serviceusage.services.use"])
    )
    error_message = "Use the dedicated speech identity with only service consumption rights."
  }
}

run "keep_both_callers" {
  command = plan
  variables {
    azure_workloads     = { ai-gateway = { identity_name = "original" } }
    gateway_application = { name = "extra", object_id = "00000000-0000-4000-8000-000000000004" }
    enable_drill_speech = true
  }
  override_data {
    target = data.azuread_service_principal.gateway_app
    values = { object_id = "00000000-0000-4000-8000-000000000004", type = "Application" }
  }
  assert {
    condition = (
      google_iam_workload_identity_pool_provider.azure[0].attribute_condition == "assertion.sub in ['00000000-0000-4000-8000-000000000003', '00000000-0000-4000-8000-000000000004']" &&
      length(google_service_account.azure) == 1 && length(google_service_account_iam_member.azure) == 1 &&
      google_service_account_iam_member.gateway_app[0].role == "roles/iam.workloadIdentityUser" &&
      google_service_account_iam_member.speech_gateway_app[0].role == "roles/iam.workloadIdentityUser" &&
      terraform_data.gemini_spend_cap.input.amount == "15"
    )
    error_message = "Keep both callers and the original cap, reusing only the enabled accounts."
  }
}

run "extra_caller_cannot_be_managed" {
  command = plan
  variables {
    azure_workloads     = { ai-gateway = { identity_name = "original" } }
    gateway_application = { name = "extra", object_id = "00000000-0000-4000-8000-000000000003" }
  }
  expect_failures = [data.azuread_service_principal.gateway_app]
}
