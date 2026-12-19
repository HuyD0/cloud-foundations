# Auth comes from the environment, so no secrets live in code:
#   CI (GitHub Actions): DATABRICKS_AUTH_TYPE=github-oidc, DATABRICKS_HOST, DATABRICKS_CLIENT_ID
#   Local: `databricks auth login` profile, as before.
provider "databricks" {}
