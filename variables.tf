variable "databricks_host" {
  description = "Databricks workspace URL (dev workspace)."
  type        = string
  default     = "https://adb-7405609799238491.11.azuredatabricks.net"
}

variable "databricks_auth_type" {
  description = "Databricks provider auth: azure-cli for local runs, github-oidc in CI."
  type        = string
  default     = "azure-cli"
}

variable "directory_name" {
  description = "Name of the empty test folder to create at the Databricks workspace root. Leave unset to use terraform-local-test-<your user name>."
  type        = string
  default     = null

  validation {
    condition     = var.directory_name == null || (can(regex("^[A-Za-z0-9._-]+$", var.directory_name)) && !contains([".", ".."], coalesce(var.directory_name, ".")))
    error_message = "directory_name must be a single folder name using only letters, numbers, '.', '_' and '-' (no spaces or slashes), and must not be '.' or '..'."
  }
}

variable "gateway_catalog" {
  description = "Unity Catalog catalog that holds the AI gateway resources."
  type        = string
  default     = "dbx_dev"
}

variable "gateway_schema" {
  description = "Unity Catalog schema that holds the AI gateway resources."
  type        = string
  default     = "default"
}

variable "gateway_models" {
  description = "Anthropic models the provider service may route to."
  type        = list(string)
  default     = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
}

variable "anthropic_secret_name" {
  description = "Unity Catalog secret reference for the Anthropic API key, in the form secrets/<catalog>.<schema>.<name>."
  type        = string
  default     = "secrets/dbx_dev.default.anthropic_api_key"
}

variable "create_smoke_test_directory" {
  description = "Create the empty smoke-test folder. Off by default so CI only manages the AI gateway resources."
  type        = bool
  default     = false
}
