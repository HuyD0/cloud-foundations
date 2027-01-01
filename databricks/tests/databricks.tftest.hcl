# Offline: the provider is mocked and the other folders' values are made up.
mock_provider "databricks" {}
mock_provider "databricks" {
  alias = "account"
  mock_resource "databricks_group" {
    defaults = { id = "7" }
  }
  mock_resource "databricks_service_principal" {
    defaults = { id = "8" }
  }
}

override_data {
  target = data.terraform_remote_state.foundry
  values = {
    outputs = {
      gateway = { base_url = "https://aif.openai.azure.com", access_connector_id = "/subscriptions/x/accessConnectors/f", models = ["gpt-5.4-mini"] }
    }
  }
}

override_data {
  target = data.terraform_remote_state.bootstrap
  values = {
    outputs = {
      databricks_pipeline_principal = { id = "42", application_id = "00000000-0000-4000-8000-000000000009" }
      admins_group                  = { name = "sg-platform-dev-admins", object_id = "00000000-0000-4000-8000-000000000011", databricks_id = "5" }
    }
  }
}
override_data {
  target = data.terraform_remote_state.azure
  values = {
    outputs = {
      workspace    = { host = "https://adb-1.1.azuredatabricks.net", id = "1" }
      data_storage = { url = "abfss://unity-catalog@data.dfs.core.windows.net", access_connector_id = "/subscriptions/x/accessConnectors/c" }
    }
  }
}

run "follows_the_azure_folder" {
  assert {
    condition     = output.workspace_host == "https://adb-1.1.azuredatabricks.net" && databricks_external_location.data.url == "abfss://unity-catalog@data.dfs.core.windows.net"
    error_message = "The workspace and storage must come from azure/."
  }
  assert {
    condition     = databricks_catalog.platform.storage_root == "abfss://unity-catalog@data.dfs.core.windows.net/platform_dev"
    error_message = "The catalog must live on our own storage."
  }
  assert {
    condition     = databricks_catalog.platform.force_destroy && databricks_schema.ai_gateway.force_destroy
    error_message = "A destroy must not stop because the catalog has something in it."
  }
}

run "groups_hold_the_permissions" {
  assert {
    condition     = databricks_catalog.platform.owner == "sg-platform-dev-admins" && databricks_schema.ai_gateway.owner == "sg-platform-dev-admins"
    error_message = "A group must own the catalog, not a person."
  }
  assert {
    condition     = databricks_credential.foundry.purpose == "SERVICE" && databricks_grant.foundry.principal == "platform-dev-deployers"
    error_message = "Foundry must be reached with a managed identity that only the pipeline may use."
  }
}

run "the_warehouse_stays_small_and_stops_itself" {
  assert {
    condition     = databricks_sql_endpoint.shared.cluster_size == "2X-Small" && databricks_sql_endpoint.shared.max_num_clusters == 1
    error_message = "The warehouse must be one cluster of the smallest size. Anything bigger costs more for every query."
  }
  assert {
    condition     = databricks_sql_endpoint.shared.auto_stop_mins == 5
    error_message = "The warehouse must stop after 5 idle minutes. 0 means it never stops and is paid for all day."
  }
}

run "tags_match_azure" {
  assert {
    condition     = toset(keys(databricks_entity_tag_assignment.catalog)) == toset(["workload", "env", "owner", "cost_center", "managed_by", "repo"])
    error_message = "The catalog must carry the full set of tags."
  }
}

run "only_the_admins_group_administers" {
  assert {
    condition     = databricks_mws_permission_assignment.admins.principal_id == 5 && databricks_group.deployers.display_name == "platform-dev-deployers"
    error_message = "The workspace is administered by the group bootstrap/ made."
  }
}

run "only_the_pipeline_manages_the_gateway" {
  assert {
    condition     = databricks_grant.ai_gateway.principal == "platform-dev-deployers"
    error_message = "Only the gateway pipeline may manage model services."
  }
}
