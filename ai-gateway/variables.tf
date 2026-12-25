# No defaults on purpose. Set these in terraform.tfvars, which Git ignores. The first ones must match settings.json.

variable "subscription_id" {
  description = "Azure subscription. The same one as in ai-gateway-foundation/."
  type        = string
}

variable "tenant_id" {
  description = "Entra tenant of that subscription."
  type        = string
}

variable "databricks_account_id" {
  description = "Databricks account that holds the workspace."
  type        = string
}

variable "image" {
  description = "Public image on GitHub's registry, fixed to an exact build: ghcr.io/OWNER/NAME@sha256:DIGEST. Used when the app is first made. After that the deploy script changes it."
  type        = string

  validation {
    condition     = can(regex("^ghcr\\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", var.image))
    error_message = "image must look like ghcr.io/owner/name@sha256:<64 characters>. A tag can be moved to other code; a digest cannot."
  }
}

variable "anthropic" {
  description = "What the Anthropic Console gave you (docs/ai-gateway/CONSOLE-STEPS.md), and the model to call."
  type = object({
    organization_id    = string
    workspace_id       = string
    service_account_id = string
    federation_rule_id = string
    model              = string
  })
}

variable "openai" {
  description = "What OpenAI's settings gave you (docs/ai-gateway/CONSOLE-STEPS.md), and the model to call."
  type = object({
    identity_provider_id = string
    service_account_id   = string
    model                = string
  })
}

variable "traced_apps" {
  description = "Apps whose model calls are traced. Each gets its own experiment and tables."
  type        = set(string)

  validation {
    condition     = alltrue([for app in var.traced_apps : can(regex("^[a-z][a-z0-9-]*$", app))])
    error_message = "App names are lower-case letters, numbers and hyphens, starting with a letter."
  }
}

variable "trace_app" {
  description = "The one of traced_apps whose experiment the service is told about. The service takes a single experiment today."
  type        = string

  validation {
    condition     = contains(var.traced_apps, var.trace_app)
    error_message = "trace_app must be one of traced_apps."
  }
}

variable "spend_tables" {
  description = "Tables for the spend counters."
  type        = set(string)
  default     = ["spend"]

  validation {
    condition     = alltrue([for table in var.spend_tables : can(regex("^[A-Za-z][A-Za-z0-9]{2,62}$", table))])
    error_message = "Table names are 3 to 63 letters and numbers, starting with a letter."
  }
}

variable "probe_token" {
  description = "Only for the test image, which refuses calls without it. Leave null for the real service. Set it with TF_VAR_probe_token. Terraform keeps it in the state."
  type        = string
  default     = null
  sensitive   = true
}
