mock_provider "azuread" {}
mock_provider "azapi" {}
mock_provider "azurerm" {}

# Use distinct fictional, correctly shaped IDs so the cross-wiring test is meaningful.
override_resource {
  target = azurerm_resource_group.hub
  values = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example" }
}
override_resource {
  target = azapi_resource.account
  values = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example/providers/Microsoft.Storage/storageAccounts/example" }
}

override_resource {
  target = azapi_resource.table["shopping"]
  values = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example/providers/Microsoft.Storage/storageAccounts/example/tableServices/default/tables/hubshopping" }
}
override_resource {
  target = azuread_application.role["shopping"]
  values = { id = "/applications/00000000-0000-0000-0000-000000000001", client_id = "00000000-0000-0000-0000-000000000001" }
}
override_resource {
  target = azuread_service_principal.role["shopping"]
  values = { object_id = "00000000-0000-0000-0000-000000000011" }
}
override_resource {
  target = azapi_resource.table["identity"]
  values = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example/providers/Microsoft.Storage/storageAccounts/example/tableServices/default/tables/hubidentity" }
}
override_resource {
  target = azuread_application.role["identity"]
  values = { id = "/applications/00000000-0000-0000-0000-000000000002", client_id = "00000000-0000-0000-0000-000000000002" }
}
override_resource {
  target = azuread_service_principal.role["identity"]
  values = { object_id = "00000000-0000-0000-0000-000000000012" }
}
variables {
  certificates = {
    shop = { role = "shopping", pem = "-----BEGIN CERTIFICATE-----\nYQ==\n-----END CERTIFICATE-----", expires = "2030-01-01T00:00:00Z" }
    auth = { role = "identity", pem = "-----BEGIN CERTIFICATE-----\nYg==\n-----END CERTIFICATE-----", expires = "2030-01-01T00:00:00Z" }
  }
}
run "only_table_scoped_roles" {
  assert {
    condition = (length(azurerm_role_assignment.table) == 2 &&
      length(azapi_resource.table) == 2 &&
      alltrue([for k, a in azurerm_role_assignment.table :
        a.scope == azapi_resource.table[k].id &&
        a.principal_id == azuread_service_principal.role[k].object_id &&
        azuread_service_principal.role[k].client_id == azuread_application.role[k].client_id &&
        azapi_resource.table[k].name == "hub${k}" &&
        azuread_application.role[k].sign_in_audience == "AzureADMyOrg"
    ]))
    error_message = "Keep the two identities and scopes separate."
  }
  assert {
    condition = (length(one(azurerm_role_definition.rows.permissions).actions) == 0 &&
      length(one(azurerm_role_definition.rows.permissions).data_actions) == 5 &&
      alltrue([for action in one(azurerm_role_definition.rows.permissions).data_actions :
        startswith(action, "Microsoft.Storage/storageAccounts/tableServices/tables/entities/") && !strcontains(action, "*")
    ]))
    error_message = "No management rights or wildcard grants."
  }
  assert {
    condition = (azapi_resource.account.body.properties.allowSharedKeyAccess == false &&
      !azapi_resource.account.body.properties.allowBlobPublicAccess &&
      azapi_resource.account.body.properties.supportsHttpsTrafficOnly &&
      azapi_resource.account.body.properties.minimumTlsVersion == "TLS1_2" &&
    azapi_resource.account.body.sku.name == "Standard_LRS")
    error_message = "Use Entra over HTTPS and standard local replication."
  }
}
run "one_role_is_not_enough" {
  command = plan
  variables {
    certificates = { shop = { role = "shopping", pem = "-----BEGIN CERTIFICATE-----\nYQ==\n-----END CERTIFICATE-----", expires = "2030-01-01T00:00:00Z" } }
  }
  expect_failures = [var.certificates]
}
