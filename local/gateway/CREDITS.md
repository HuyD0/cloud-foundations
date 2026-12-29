# Prefer expiring model credit

This feature is off unless the owner supplies a private snapshot and approves which labs can receive
each feature. Provider dashboards remain the source of truth. Cloud credits can exclude particular
models, projects, regions or purchases. Confirm coverage before adding a model. Never assume a chat
subscription pays for the API. No new admin key, model call or paid balance poll is needed.

The operator can inspect balances with the owner in the signed-in consoles and maintain
`credits.json` in the private gateway directory. Store only amounts, times and model choices.
Keep it owner-only and restart the reviewed release to pick up a new snapshot. In a different
environment the equivalent setting is `GATEWAY_CREDITS`. Use a real allowed feature in place of
the example. These numbers and future dates are deliberately illustrative.

```json
{
  "balances": {
    "google": {
      "checked": "2030-01-10T10:00:00Z",
      "expires": "2030-01-12T00:00:00Z",
      "remaining_micros": 2000000,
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

1. Enter the eligible balance in millionths of a US dollar. Put the earliest expiring eligible model
   first, then the next choice. Order is explicit so the owner decides quality and privacy boundaries.
   The gateway does not probe live model health or fetch balances. Disable unavailable models by
   removing them from `enabled_models`.
2. The gateway skips missing provider setup, incompatible requests, expired balances, a new UTC month
   and snapshots aged 24 hours. Unknown prices are refused. It atomically checks the largest possible
   cost against the credit estimate **and** the normal caps. The amount is a conservative ceiling
   on total monthly gateway spending at that provider. Prior spending this month is subtracted again
   even when it predates the snapshot. This can leave some credit unused. Other services' spending,
   delayed billing and price changes can still lead to a charge.
3. An insufficient provider allowance can select the next candidate before sending the prompt.
   Per-install and app limits still stop the request. Once a request goes to a provider it is never
   replayed at another one. Provider failures are returned to the caller.
4. With `allow_standard` false, exhausted choices stop with a spending refusal. Setting it true
   explicitly permits the normal, potentially paid default after those choices. Features with no
   policy keep their existing behaviour. Do not enable paid fallback without the owner's approval.
5. `make gateway-credits` reads local trace history, showing estimated cost and remaining allowance.
   Missing or reserved traces can make estimates incomplete. The actual routing decision uses
   versioned Azure table counters shared across both endpoints, independent of this report.
   An estimated credit route is not evidence that a provider applied a discount.
