# The first five are what docs/ai-gateway/CONSOLE-STEPS.md asks for. ai-gateway/ reads them all.

output "identity_client_id" {
  description = "The identity's client ID. The gateway uses it to ask for its token."
  value       = azurerm_user_assigned_identity.gateway.client_id
}

output "identity_object_id" {
  description = "The identity's object ID. This is the 'subject' the labs pin their trust to."
  value       = azurerm_user_assigned_identity.gateway.principal_id
}

output "tenant_id" {
  description = "The Entra tenant. The labs pin this too."
  value       = var.tenant_id
}

output "audience_client_id" {
  description = "The audience a lab must expect in the token: this ID, without api:// in front."
  value       = azuread_application.audience.client_id

  # A token cannot be asked for until both of these exist.
  depends_on = [azuread_application_identifier_uri.audience, azuread_service_principal.audience]
}

output "issuer_url" {
  description = "Who signs the token. The labs read its public keys from here."
  value       = "https://login.microsoftonline.com/${var.tenant_id}/v2.0"
}

output "identity_id" {
  description = "The identity's Azure resource ID, for attaching it to the container app."
  value       = azurerm_user_assigned_identity.gateway.id
}

output "identity_name" {
  value = azurerm_user_assigned_identity.gateway.name
}

output "resource_group_name" {
  value = azurerm_resource_group.gateway.name
}

output "environment_id" {
  description = "The Container Apps environment the gateway runs in."
  value       = azapi_resource.environment.id
}

output "environment_name" {
  value = azapi_resource.environment.name
}
