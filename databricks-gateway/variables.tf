variable "databricks_auth_type" {
  description = "How to sign in to Databricks: azure-cli, or github-oidc in the gateway workflow and github-oidc-azure in the infrastructure one."
  type        = string
  default     = "azure-cli"
}

variable "model_services" {
  description = "What apps can call, by name. Use the model's family as the name, not its version, so an upgrade changes nothing in the apps."
  type = map(object({
    model     = string
    api_types = list(string)
  }))

  validation {
    condition     = alltrue([for name in keys(var.model_services) : can(regex("^[a-z][a-z0-9_]*$", name)) && !endswith(name, "_provider")])
    error_message = "Names must be lower-case letters, numbers and underscores, and not end in _provider, which provider services use."
  }
}

variable "requests_per_minute" {
  description = "How many requests each app may make to each model service in a minute."
  type        = number
  default     = 60
}
