# No defaults on purpose. Set these in terraform.tfvars, which Git ignores. The first ones must match settings.json.

variable "subscription_id" {
  description = "Azure subscription to build in."
  type        = string
}

variable "tenant_id" {
  description = "Entra tenant of that subscription."
  type        = string
}
