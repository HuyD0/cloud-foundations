mock_provider "azuread" {}
mock_provider "azapi" {}
mock_provider "azurerm" {}

variables {
  certificates = {
    first = { pem = "-----BEGIN CERTIFICATE-----\nYQ==\n-----END CERTIFICATE-----", expires = "2031-01-01T00:00:00Z" }
    next  = { pem = "-----BEGIN CERTIFICATE-----\nYg==\n-----END CERTIFICATE-----", expires = "2032-01-01T00:00:00Z" }
  }
}

run "one_alpha_identity_for_five_tables" {
  command = plan
  assert {
    condition = (
      length(azuread_application_certificate.role) == 2 &&
      azuread_application.alpha.sign_in_audience == "AzureADMyOrg" &&
      length(azurerm_role_assignment.table) == 5 &&
      toset([for t in azapi_resource.table : t.name]) == toset(["drilldocs", "drillevents", "drilllessons", "drillboard", "drillsummaries"]) &&
      alltrue([for r in azurerm_role_assignment.table : r.principal_type == "ServicePrincipal"])
    )
    error_message = "One identity and overlapping certificates, five progress tables."
  }
  assert {
    condition = (
      length(azurerm_role_definition.rows.permissions) == 1 &&
      length(one(azurerm_role_definition.rows.permissions).actions) == 0 &&
      toset(one(azurerm_role_definition.rows.permissions).data_actions) == toset([for action in ["read", "write", "delete", "add/action", "update/action"] : "Microsoft.Storage/storageAccounts/tableServices/tables/entities/${action}"]) &&
      !azapi_resource.account.body.properties.allowSharedKeyAccess &&
      !azapi_resource.account.body.properties.allowBlobPublicAccess &&
      azapi_resource.account.body.properties.minimumTlsVersion == "TLS1_2" &&
      azapi_resource.account.body.properties.supportsHttpsTrafficOnly &&
      azapi_resource.account.body.sku.name == "Standard_LRS"
    )
    error_message = "Use row grants only, Entra, HTTPS and standard local redundancy."
  }
}

run "no_private_keys" {
  command = plan
  variables {
    certificates = { first = { pem = "invalid private data", expires = "2032-01-01T00:00:00Z" } }
  }
  expect_failures = [var.certificates]
}
