variable "directory_name" {
  description = "Name of the empty smoke-test directory to create at the Databricks workspace root."
  type        = string
  default     = "terraform-local-test"

  validation {
    condition     = length(trimspace(var.directory_name)) > 0 && !strcontains(var.directory_name, "/") && !strcontains(var.directory_name, "\\")
    error_message = "directory_name must be a non-empty single directory name, without slashes."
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
  description = "Databricks secret reference for the Anthropic API key (scope/key)."
  type        = string
  default     = "claude-api/anthropic_api_key"
}
