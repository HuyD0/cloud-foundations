variable "admins" {
  description = "Other people who administer the platform, by Entra sign-in name. You are always included. Set it in terraform.tfvars, which Git ignores, because this repo is public."
  type        = set(string)
  default     = []
}

variable "databricks_admins" {
  description = "Databricks usernames to add to the admins group directly. Only for someone whose Databricks username differs from their Entra sign-in name. Set it in terraform.tfvars too."
  type        = set(string)
  default     = []
}
