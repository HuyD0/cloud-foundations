# A manual, single-use Linux worker. No listener, target repo or credentials in state.
locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  name     = "ci-${local.settings.environment}-${local.settings.location}"
  tags     = merge(local.settings.tags, { workload = "ci", env = local.settings.environment })
  # actions/actions-runner 2.339.1, linux/amd64. The Apple VM uses a different manifest.
  runner = "ghcr.io/actions/actions-runner@sha256:f27b6b17cac3d21c17d5c04f785d5230fae2f5d728c1aecb2038bbcf2ad3eae7"
}

variable "allow_manual_runner" {
  description = "Confirm an isolated, manual runner. A deployment never authorizes an execution."
  type        = bool
  nullable    = false
  default     = false
  validation {
    condition     = var.allow_manual_runner
    error_message = "Review ci-jobs/README.md and obtain approval before enabling this stack."
  }
}

resource "azurerm_resource_group" "ci" {
  name     = "rg-${local.name}"
  location = local.settings.location
  tags     = local.tags
}

resource "azurerm_container_app_environment" "ci" {
  name                = "cae-${local.name}"
  location            = azurerm_resource_group.ci.location
  resource_group_name = azurerm_resource_group.ci.name
  tags                = local.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

resource "azurerm_container_app_job" "test" {
  name                         = "caj-${local.name}"
  location                     = azurerm_resource_group.ci.location
  resource_group_name          = azurerm_resource_group.ci.name
  container_app_environment_id = azurerm_container_app_environment.ci.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 900
  replica_retry_limit          = 0
  tags                         = local.tags

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  # The trusted dispatcher temporarily replaces this sentinel outside Terraform.
  secret {
    name  = "jit"
    value = "disabled"
  }

  template {
    container {
      name    = "runner"
      image   = local.runner
      cpu     = 2
      memory  = "4Gi"
      command = ["/bin/bash", "-ec"]
      args    = [file("${path.module}/start.sh")]
      env {
        name        = "CI_JIT"
        secret_name = "jit"
      }
    }
  }
}

output "job_id" {
  value = azurerm_container_app_job.test.id
}
