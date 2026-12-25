# Two layers. The budget watches everything in the project and sends email. The spend cap
# watches model calls only and pauses them.

resource "google_billing_budget" "monthly" {
  provider = google.billing

  billing_account = var.billing_account
  display_name    = "${local.project_id} monthly"

  budget_filter {
    projects               = ["projects/${local.project_number}"]
    calendar_period        = "MONTH"
    credit_types_treatment = "EXCLUDE_ALL_CREDITS"
  }

  amount {
    specified_amount {
      units = tostring(var.monthly_budget)
    }
  }

  # Emails the billing account's admins at each step.
  dynamic "threshold_rules" {
    for_each = [0.5, 0.9, 1.0]
    content {
      threshold_percent = threshold_rules.value
    }
  }

  depends_on = [time_sleep.apis_ready]
}

# The Google provider cannot set a spend cap yet, so a script calls Google's API. Terraform
# still creates it, replaces it when the amount changes and removes it on destroy. It cannot
# notice a cap edited by hand in the console.
resource "terraform_data" "gemini_spend_cap" {
  input = {
    billing_account = var.billing_account
    project_id      = local.project_id
    amount          = tostring(var.gemini_monthly_cap)
    script          = "${path.module}/scripts/spend_cap.py"
  }
  triggers_replace = [var.billing_account, local.project_id, var.gemini_monthly_cap]

  provisioner "local-exec" {
    command = "python3 \"$SCRIPT\" create"
    environment = {
      SCRIPT          = self.input.script
      BILLING_ACCOUNT = self.input.billing_account
      PROJECT_ID      = self.input.project_id
      AMOUNT          = self.input.amount
    }
  }

  provisioner "local-exec" {
    when    = destroy
    command = "python3 \"$SCRIPT\" delete"
    environment = {
      SCRIPT          = self.input.script
      BILLING_ACCOUNT = self.input.billing_account
      PROJECT_ID      = self.input.project_id
    }
  }

  depends_on = [time_sleep.apis_ready]
}
