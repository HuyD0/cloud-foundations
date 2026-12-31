mock_provider "azurerm" {
  mock_resource "azurerm_container_app_environment" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/test" }
  }
}

run "no_implicit_deployment" {
  command         = plan
  expect_failures = [var.allow_manual_runner]
}

run "one_ephemeral_worker" {
  variables {
    allow_manual_runner = true
  }
  assert {
    condition = (
      [for p in azurerm_container_app_environment.ci.workload_profile : p.workload_profile_type] == ["Consumption"] &&
      azurerm_container_app_environment.ci.infrastructure_subnet_id == null &&
      azurerm_container_app_environment.ci.log_analytics_workspace_id == null &&
      azurerm_container_app_environment.ci.logs_destination == null
    )
    error_message = "Keep the CI environment isolated, consumption-only and outside application logging."
  }
  assert {
    condition = (
      length(azurerm_container_app_job.test.event_trigger_config) == 0 &&
      length(azurerm_container_app_job.test.schedule_trigger_config) == 0 &&
      length(azurerm_container_app_job.test.identity) == 0 &&
      length(azurerm_container_app_job.test.registry) == 0 &&
      azurerm_container_app_job.test.manual_trigger_config[0].parallelism == 1 &&
      azurerm_container_app_job.test.manual_trigger_config[0].replica_completion_count == 1 &&
      azurerm_container_app_job.test.replica_timeout_in_seconds == 900 &&
      azurerm_container_app_job.test.replica_retry_limit == 0
    )
    error_message = "No automatic trigger, cloud identity, registry credentials, parallel copies or retries."
  }
  assert {
    condition = (
      length(azurerm_container_app_job.test.template[0].container) == 1 &&
      azurerm_container_app_job.test.template[0].container[0].cpu == 2 &&
      azurerm_container_app_job.test.template[0].container[0].memory == "4Gi" &&
      can(regex("@sha256:[0-9a-f]{64}$", azurerm_container_app_job.test.template[0].container[0].image)) &&
      one(azurerm_container_app_job.test.secret).value == "disabled"
    )
    error_message = "Use the reviewed size, immutable image and inert registration."
  }
}
