# Prefer expiring model credit

This feature is off unless the owner supplies a private snapshot and approves which labs can receive
each feature. Provider dashboards remain the source of truth. Cloud credits can exclude particular
models, projects, regions or purchases. Confirm coverage before adding a model. Never assume a chat
subscription pays for the API. No new admin key, model call or paid balance poll is needed.

The [local billing MCP](billing/README.md) can report private observations without changing this
policy. The operator can inspect balances with the owner in the signed-in consoles and maintain
`credits.json` in the private gateway directory. Store only amounts, times and model choices.
Keep it owner-only and restart the reviewed release to pick up a new snapshot. In a different
environment the equivalent setting is `GATEWAY_CREDITS`. Use a real allowed feature in place of
the example. These numbers and future dates are deliberately illustrative.

```json
{
  "balances": {
    "google": {
      "checked": "2030-01-10T10:00:00Z",
      "remaining_micros": 3000000,
      "grants": [
        {"kind": "promotion", "remaining_micros": 2000000, "expires": "2030-01-12T00:00:00Z", "approved": true},
        {"kind": "purchased", "remaining_micros": 1000000, "expires": "2030-06-01T00:00:00Z", "approved": false}
      ],
      "enabled_models": ["google/gemini-3.5-flash-lite"]
    },
    "anthropic": {
      "checked": "2030-01-10T10:00:00Z",
      "expires": "2030-01-20T00:00:00Z",
      "remaining_micros": 1000000,
      "enabled_models": ["claude-haiku-5-5"]
    }
  },
  "routes": {
    "example-ask": {
      "order": ["google/gemini-3.5-flash-lite", "claude-haiku-5-5"],
      "allow_standard": false
    }
  }
}
```

The example has $3 in the first account. Only the $2 promotion is approved. The later $1 stays
blocked. The provider total must equal the sum of the grants. It never counts as another grant.
Mark a grant of uncertain origin `unverified` and leave it unapproved. List only models covered by
every approved grant at that provider. Group otherwise identical rows before importing them.
The original single-expiry format means the whole allowance is approved. Use it only for one
confirmed grant. Keep separate grants when their dates or approval differ.

1. Enter the eligible balance in millionths of a US dollar. List only approved models for each feature.
   The earliest expiry wins. The order in the list breaks ties. Each expiry adds a choice up to
   the combined amount through that date. Once an earlier allowance is too small, other providers
   expiring before the next one get their turn. All choices at one provider use one spending counter.
   The gateway accepts up to 16 grants per provider and 16 model and expiry pairs per feature.
   The gateway does not probe live model health or fetch balances. Disable unavailable models by
   removing them from `enabled_models`.
2. The gateway skips missing provider setup, incompatible requests, expired balances, a new UTC month
   and snapshots aged 24 hours. Unknown prices are refused. It atomically checks the largest possible
   cost against the credit estimate **and** the normal caps. By default it subtracts all gateway
   spending at this provider this UTC month. This can leave some credit unused. Only if the statement
   already includes confirmed, settled gateway charges from this month, put the portion already counted
   in the balance's optional `included_spend_micros` field. For example, if the balance shows $5 left
   after $2 of $3 tracked spending, set that field to 2000000. The estimate is $4. Never include pending
   charges, other apps or a previous month. An offset larger than the counter blocks that credit.
   Other services' spending, delayed billing and price changes can still lead to a charge.
3. An insufficient provider allowance can select the next candidate before sending the prompt.
   Per-install and app limits still stop the request. Once a request goes to a provider it is never
   replayed at another one. Provider failures are returned to the caller. When a provider reports
   it is busy, future requests with credit rules skip it for its stated delay in seconds (up to an
   hour) or one minute by default. This short pause resets on restart.
4. With `allow_standard` false, exhausted choices stop with a spending refusal. Setting it true
   explicitly permits the normal, potentially paid default after those choices. Features with no
   policy keep their existing behaviour. Do not enable paid fallback without the owner's approval.
5. `make gateway-credits` reads local trace history, showing cost for credit routes and other routes,
   the estimated allowance left and when to check again.
   If older charges have no provider label, the report includes them in the total, shows them
   separately and withholds remaining balances. Check each statement before enabling routes.
   Missing or reserved traces can make estimates incomplete. The actual routing decision uses
   versioned Azure table counters shared across both endpoints, independent of this report.
   An estimated credit route is not evidence that a provider applied a discount.
