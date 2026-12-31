variable "billing_account" {
  description = "Billing account ID, like 012345-6789AB-CDEF01. Pays for the project; the budget and the spend cap live on it."
  type        = string

  validation {
    condition     = can(regex("^[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}$", var.billing_account))
    error_message = "billing_account must look like 012345-6789AB-CDEF01."
  }
}

variable "monthly_budget" {
  description = "Monthly budget for the whole project, in the billing account's currency. Sends email; does not stop spending."
  type        = number
  default     = 20

  validation {
    condition     = var.monthly_budget >= 1 && floor(var.monthly_budget) == var.monthly_budget
    error_message = "monthly_budget must be a whole number of at least 1."
  }
}

variable "gemini_monthly_cap" {
  description = "Monthly limit on model calls, in the same currency. Google pauses the AI service until the next month when it is reached. Not instant, so set it a little under your real limit."
  type        = number
  default     = 15

  validation {
    condition     = var.gemini_monthly_cap >= 1 && floor(var.gemini_monthly_cap) == var.gemini_monthly_cap
    error_message = "gemini_monthly_cap must be a whole number of at least 1."
  }

  validation {
    condition     = var.gemini_monthly_cap <= var.monthly_budget
    error_message = "gemini_monthly_cap must not be more than monthly_budget."
  }
}

variable "workload" {
  description = "First part of the project's name. The environment and a random ending are added to make its ID."
  type        = string
  default     = "ai-platform"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,16}[a-z0-9]$", var.workload))
    error_message = "workload must be 4 to 18 lower-case letters, numbers and hyphens, starting with a letter."
  }
}

variable "org_id" {
  description = "Google Cloud organization to create the project in. Null for a personal account without one."
  type        = string
  default     = null
}

variable "existing_project_id" {
  description = "Use this project instead of creating one, if your account cannot create projects through Terraform. 'terraform destroy' then empties it but does not delete it."
  type        = string
  default     = null
}

variable "region" {
  description = "Region for the apps' state bucket. It does not choose where models run."
  type        = string
  default     = "northamerica-northeast2"
}

variable "azure_workloads" {
  description = "Azure managed identities that may call Gemini. Short name => the identity's name in Azure. The identity must exist first. roles adds more than model calls."
  type = map(object({
    identity_name = string
    roles         = optional(set(string), [])
  }))
  default = {}

  validation {
    condition     = alltrue([for name in keys(var.azure_workloads) : can(regex("^[a-z][a-z0-9-]{1,18}[a-z0-9]$", name))])
    error_message = "Workload names must be 3 to 20 lower-case letters, numbers and hyphens, starting with a letter."
  }

  # Project-wide roles only. Bucket or dataset access is granted on that bucket or dataset.
  validation {
    condition = alltrue([for w in var.azure_workloads : length(setsubtract(w.roles, [
      "roles/aiplatform.user",
      "roles/bigquery.jobUser",
      "roles/pubsub.publisher",
      "roles/run.invoker",
    ])) == 0])
    error_message = "Allowed roles: aiplatform.user, bigquery.jobUser, pubsub.publisher, run.invoker. Grant anything else on the single resource it is for."
  }
}

variable "apps" {
  description = "Optional. App repos that may deploy to the project from GitHub Actions. Empty leaves out the GitHub sign-in. The key is a short app name; repository_id comes from: gh api repos/OWNER/REPO --jq .id"
  type = map(object({
    repository_id = string
    calls_azure   = optional(bool, false)
    deploy_roles  = optional(set(string), ["roles/run.admin", "roles/artifactregistry.admin", "roles/secretmanager.admin"])
    plan_roles    = optional(set(string), ["roles/run.viewer", "roles/artifactregistry.reader", "roles/secretmanager.viewer", "roles/iam.securityReviewer"])
  }))
  default = {}

  validation {
    condition     = alltrue([for name, _ in var.apps : can(regex("^[a-z][a-z0-9-]{1,18}[a-z0-9]$", name))])
    error_message = "App names must be 3 to 20 lower-case letters, numbers and hyphens, starting with a letter."
  }

  validation {
    condition     = alltrue([for app in var.apps : can(regex("^[0-9]+$", app.repository_id))])
    error_message = "repository_id must be the numeric GitHub repo ID, not the repo name."
  }

  validation {
    condition     = length(distinct([for app in var.apps : app.repository_id])) == length(var.apps)
    error_message = "Each app needs its own repo: two apps with one repository_id could deploy as each other."
  }

  # Lists of what is allowed, not of what is banned: a banned list always misses a role.
  # No storage roles, because a project-wide one would open every app's Terraform state.
  validation {
    condition = alltrue([for app in var.apps : length(setsubtract(app.deploy_roles, [
      "roles/artifactregistry.admin",
      "roles/artifactregistry.writer",
      "roles/run.admin",
      "roles/run.developer",
      "roles/secretmanager.admin",
    ])) == 0])
    error_message = "deploy_roles allows only: artifactregistry.admin, artifactregistry.writer, run.admin, run.developer, secretmanager.admin."
  }

  validation {
    condition = alltrue([for app in var.apps : length(setsubtract(app.plan_roles, [
      "roles/artifactregistry.reader",
      "roles/iam.securityReviewer",
      "roles/run.viewer",
      "roles/secretmanager.viewer",
    ])) == 0])
    error_message = "plan_roles allows only: artifactregistry.reader, iam.securityReviewer, run.viewer, secretmanager.viewer."
  }
}

variable "extra_apis" {
  description = "Other Google services to turn on, for example [\"bigquery.googleapis.com\"]. Turning one on grants nobody access and costs nothing until it is used."
  type        = set(string)
  default     = []

  validation {
    condition     = alltrue([for api in var.extra_apis : can(regex("^[a-z0-9-]+\\.googleapis\\.com$", api))])
    error_message = "Use full service names, like bigquery.googleapis.com."
  }
}

# A separate private input makes it possible to add a caller without copying
# or replacing the azure_workloads map in the owner's existing settings.
variable "gateway_application" {
  type    = object({ name = string, object_id = string })
  default = null
  validation {
    condition = var.gateway_application == null ? true : (
      contains(keys(var.azure_workloads), "ai-gateway") &&
      length(trimspace(var.gateway_application.name)) > 0 &&
      can(regex("^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", var.gateway_application.object_id))
    )
    error_message = "Only an existing ai-gateway workload can trust a named, pinned application."
  }
}
