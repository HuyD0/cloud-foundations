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

run "sign_ins_are_logged" {
  command = plan

  assert {
    condition     = toset(keys(google_project_iam_audit_config.sign_ins)) == toset(["iam.googleapis.com", "sts.googleapis.com"]) && alltrue([for c in google_project_iam_audit_config.sign_ins : one(c.audit_log_config).log_type == "ADMIN_READ"])
    error_message = "Both steps of a keyless sign-in must be logged."
  }
  assert {
    condition     = contains(keys(google_project_service.this), "logging.googleapis.com")
    error_message = "The logs cannot be read while this service is off."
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
