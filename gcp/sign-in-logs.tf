# Writes a line in the project's log each time an outside identity signs in, from Azure or GitHub:
# one when its token is exchanged, one when it becomes a service account. Google leaves these off.
# Kept 30 days. Free here: Google charges only above 50 GiB a month.
# https://docs.cloud.google.com/iam/docs/audit-logging/examples-workload-identity
resource "google_project_iam_audit_config" "sign_ins" {
  for_each = toset(["iam.googleapis.com", "sts.googleapis.com"])

  project = local.project_id
  service = each.value

  audit_log_config {
    log_type = "ADMIN_READ"
  }

  depends_on = [time_sleep.apis_ready]
}
