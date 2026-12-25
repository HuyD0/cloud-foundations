"""Create or delete the monthly spend cap on model calls. Run by Terraform (budget.tf).

Uses your 'gcloud auth application-default login' sign-in. The token is never printed.
API: https://docs.cloud.google.com/billing/docs/how-to/budget-api-spend-cap
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("BUDGETS_API", "https://billingbudgets.googleapis.com/v1")
WAIT = int(os.environ.get("RETRY_SECONDS", "20"))
AI_SERVICE = "services/C7E2-9256-1C43"  # aiplatform.googleapis.com

account = os.environ["BILLING_ACCOUNT"]
project = os.environ["PROJECT_ID"]
name = f"{project} model cap"


def call(token, method, path, body=None):
    request = urllib.request.Request(
        f"{API}/{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "x-goog-user-project": project,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read() or b"{}")


def existing(token):
    page = ""
    while True:
        reply = call(token, "GET", f"billingAccounts/{account}/budgets?pageSize=100{page}")
        yield from (b for b in reply.get("budgets", []) if b.get("displayName") == name)
        if not reply.get("nextPageToken"):
            return
        page = f"&pageToken={reply['nextPageToken']}"


def delete(token):
    for budget in list(existing(token)):
        # Google refuses to delete a cap while it is blocking calls, so lift it first.
        if budget.get("spendCap", {}).get("outputState") == "ENFORCED":
            budget["spendCap"] = {"inputState": "AWAITING_NEXT_PERIOD"}
            call(token, "PATCH", f"{budget['name']}?updateMask=spendCap.inputState", budget)
        call(token, "DELETE", budget["name"])
        print(f"Removed the spend cap '{name}'.")


def create(token):
    delete(token)  # clears anything left by a half-finished run
    call(token, "POST", f"billingAccounts/{account}/budgets", {
        "displayName": name,
        "budgetFilter": {
            "projects": [f"projects/{project}"],
            "services": [AI_SERVICE],
            "creditTypesTreatment": "EXCLUDE_ALL_CREDITS",
            "calendarPeriod": "MONTH",
        },
        "amount": {"specifiedAmount": {"units": os.environ["AMOUNT"]}},
        "thresholdRules": [{"thresholdPercent": p} for p in (0.5, 0.8, 1.0)],
        "notificationsRule": {"enableProjectLevelRecipients": True},
        "spendCap": {"inputState": "CONFIGURED"},
    })
    print(f"Created the spend cap '{name}'.")


def main():
    action = {"create": create, "delete": delete}[sys.argv[1]]
    token = subprocess.run(
        ["gcloud", "auth", "application-default", "print-access-token"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    for attempt in range(1, 7):
        try:
            return action(token)
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:600]
            # A new project's API can answer 403 for a few minutes after it is switched on.
            if attempt == 6 or error.code not in (403, 409, 429, 500, 502, 503):
                sys.exit(f"Google answered {error.code}: {detail}")
            print(f"Google answered {error.code}. Trying again in {WAIT} seconds.")
            time.sleep(WAIT)


main()
