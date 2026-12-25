variable "models" {
  description = "Models to deploy, by deployment name. capacity is the limit in thousands of tokens a minute, shared by all apps."
  type = map(object({
    model    = string
    version  = string
    capacity = number
  }))
  default = {
    "gpt-5.4-mini" = { model = "gpt-5.4-mini", version = "2026-03-17", capacity = 50 }
  }
}

variable "monthly_budget" {
  description = "Emails the subscription's Owners at 50%, 80% and 100% of this, in the subscription's currency. It does not stop spending."
  type        = number
  default     = 20
}
