output "model_services" {
  description = "The names apps put in 'model', and what each one is today."
  value       = { for name, service in var.model_services : "${local.schema}.${name}" => service.model }
}

output "base_url" {
  description = "Where apps send their requests. Add the API's own path, such as /openai/v1 or /mlflow/v1."
  value       = "${local.platform.workspace_host}/ai-gateway"
}
