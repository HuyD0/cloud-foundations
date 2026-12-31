# Read gateway billing from a local MCP client

This is an on-demand reader for one owner. A trusted client starts a subprocess, reads replies over
standard input and output, then closes the pipes. No web server, tunnel, login job or schedule is
needed. There is no new cloud resource, API key or model call. The client may send tool results to
its model. Use it only where sharing aggregate billing information is acceptable.

## What it can answer

| Tool | Data it can read | What to check |
|---|---|---|
| `credit_grants` | Dated observations from provider dashboards | Amounts in USD, separate expiration times, expiring within 30 days, unknown or stale values |
| `gateway_spending` | This UTC month's aggregate from the local trace copy and any installed local gateway | Total, credit routes, other routes and uncertain charges |
| `credit_priority` | The two local sources above | Models with approved allowances, ordered by their next usable expiry |
| `check_billing_accounts` | Optional live account checks via the Azure and Google CLIs | Azure profile balance and currency, and whether Google billing is connected |

All tools take zero arguments. They cannot accept arbitrary URLs, account IDs, commands, paths,
queries or prompts. There are no purchase, refresh, registration or routing tools. The cloud check
can read only the accounts selected during private setup. Failure to sign in, a changed account
or missing access returns an unavailable state. A failed lookup is never a zero balance.

**A balance, a model allowance and a spending limit are different.** The Azure balance is for its
billing profile. A Google billing link only establishes the account relationship. Neither proves
that an individual model will be covered. OpenAI and Anthropic's administrative cost reports
require separate privileges and cover usage. This tool reads their dashboard observations instead.
Do not reuse browser cookies or give the serving identity billing privileges.

The reader uses the same fixed aggregation as `make gateway-credits`. It never runs a warehouse
query or refreshes the archive. If the archive is absent or over a day old, or if any cost has no
provider, the priority tool makes no recommendation. If a provider has pending costs, it skips that
provider. A stale snapshot keeps its original labels and check time but shows no current balance.
A recommendation cannot authorize spending, change app settings, or guarantee live availability.

## Rebuild and test

Use a reviewed checkout and Python 3.12 with uv. The separate lock is compiled for the local host.
Cache the pinned packages outside Git before disconnecting. Review download sizes first.

```sh
make gateway-billing-test
UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never make gateway-billing-test
```

The first run can populate the package cache. Tests use a fake home directory, synthetic trace
rows and a real [Python MCP client](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x).
They never need cloud credentials. The gateway worker does not install the MCP SDK.

## Private inputs

The owner-only folder is **Library → Application Support → Gateway Billing** in the local account.
Directories use mode 700 and files use 600. Keep this folder outside cloud sync, Git and Terraform
state. The operator supplies small JSON documents on standard input, never as command arguments.
Do not paste keys, passwords, screen captures, authorization headers or cookies.

1. Inspect each console in a trusted signed-in browser. Match the gateway project to its billing
   organization. Check model and product eligibility and the balance after pending activity.
2. Use `make gateway-billing-observe < "$PRIVATE/observed.json"` to record one or more providers.
   The input is just the **contents** of the `balances` object in the [credit guide](../CREDITS.md).
   The command updates only named providers in `observations.json`. It rejects older or duplicate
   timestamps. Run one import at a time. Use the actual check time, never renew a timestamp without
   rechecking. Omit unknown providers. Use an empty grant list and zero total for confirmed zero.
   Amounts are USD only. Do not assume a positive foreign currency amount converts at par.
3. Keep `approved` false and `enabled_models` empty until eligibility and sharing boundaries have
   been reviewed. If an expiry shows only a date, use the start of that UTC date conservatively
   and recheck before using it. Do not count a future renewal.
4. After separate approval, the optional command `make gateway-billing-pin < "$PRIVATE/scope.json"`
   checks the signed-in accounts and creates `accounts.json` once. It checks only supplied sections.
   Use the approved subscription and tenant from the existing infrastructure, the full profile path
   from [Billing Property](https://learn.microsoft.com/en-us/rest/api/billing/billing-property/get?view=rest-billing-2024-04-01),
   the existing model project ID and the matching billing account. Only identifiers belong in this file.

```json
{
  "azure": {"subscription": "<subscription>", "tenant": "<tenant>", "profile": "<billing profile resource path>"},
  "google": {"project": "<project>", "account": "<billing account>"}
}
```

The CLI check uses [Azure credit summary](https://learn.microsoft.com/en-us/rest/api/consumption/credits/get)
for a Microsoft Customer Agreement and [Google project billing metadata](https://docs.cloud.google.com/sdk/gcloud/reference/billing/projects/describe).
The checks use existing CLI sign-ins and never print the identifiers. Keep the reader separate from
the gateway. To change a billing scope, stop the client, archive the old input privately, review
the new scope, then repeat the checks. Recheck all observations for the new account.

## Connect after review

Use the client's [stdio transport](https://modelcontextprotocol.io/specification/latest/basic/transports).
Point the command at `make` with arguments `-s`, `--no-print-directory`, `-C`, the absolute path
to the trusted checkout and `gateway-billing-mcp`. Keep that checkout at an approved revision.
Make sure the client's PATH includes uv and any enabled CLI. Test with "Which credits expire first?"
and check the observation times. No browser login is performed by the server. If a login expires,
sign in privately outside the client. For an enterprise deployment use a dedicated operator profile
with read-only billing permissions. No account lookup is needed for the offline tools.

To stop, disconnect the client. To remove, remove that client entry and retain or archive the private
inputs. Rebuild from the same revision and lock, then recheck balances before using the results.
None of this changes a live gateway. Its reviewed `credits.json` policy stays separate.

References include [OpenAI credit grants](https://developers.openai.com/api/docs/guides/chatgpt-api-credits),
[OpenAI cost reports](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs)
and [Anthropic cost reports](https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api).
