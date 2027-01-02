# The gateway service

What the service does for a phone, which settings it needs, and what is still unproven.

It serves iPhone apps. An iPhone with a TestFlight build signed in and got an answer from Claude on 25 December 2026. The next day one short text question was answered by OpenAI, by Microsoft Foundry and by Google.

## What a phone calls

| Request | Body | Good answer |
|---|---|---|
| `GET /healthz` | none | `204`. Also used to wake the container |
| `POST /attest/challenge` | `{"key_id"}`, may be left out | `{"challenge", "expires_in": 300}` |
| `POST /attest/register` | `{"key_id", "attestation", "challenge"}` | `204` |
| `POST /session` | `{"key_id", "assertion", "challenge"}` | `{"token", "expires_in": 900}` |
| `POST /ai-gateway/anthropic/v1/messages` | Anthropic Messages, `"stream": true` | Claude's event stream: its own, unchanged, or one made from OpenAI's |
| `POST /ai-gateway/tts/v1/speak` | One finished reply after consent | MP3 audio within the [separate speech limit](SPEECH.md) |
| `POST /ai-gateway/tts/v1/realtime` | The same reply after a one-time offer and separate consent | WAV audio within the [optional paid limit](SPEECH.md#optional-openai-voice) |
| `POST /usage` | `{"events": [...]}`, how answers of the phone's own model went | `204` |
| `GET /models` | none | the models a person may pick, with names, companies and prices, and the one that answers until they do |
| `GET /status` | none | this install's spending and limits, day and month |

Speech accepts only a Daily Drill iPhone session. The last five need `Authorization: Bearer <token>`. `key_id`, `attestation`, `assertion` and `challenge` are base64.

What the phone signs:

- To register: the SHA-256 of the challenge's bytes.
- For a session: the SHA-256 of the text `botlane-gateway-session-v1`, the challenge's bytes, and the key ID as text, joined.

## Ask about an image and get JSON back

Use the same signed-in Messages call and an allowed model that understands images. The example uses a
placeholder for the base64 bytes and a sample model alias. A photo and a form can travel together.

```json
{
  "model": "sample",
  "stream": true,
  "max_tokens": 512,
  "messages": [{"role": "user", "content": [
    {"type": "text", "text": "Name the object."},
    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "<base64>"}}
  ]}],
  "output_config": {"format": {"type": "json_schema", "schema": {
    "type": "object", "properties": {"label": {"type": "string"}},
    "required": ["label"], "additionalProperties": false
  }}}
}
```

For an app that already has an inline data URL, the gateway also accepts
`{"type":"data_url","data":"data:image/png;base64,<base64>"}` as the image source.
Use PNG, JPEG or WebP for all routes. Only inline data is accepted. The gateway checks the declared
type and base64 encoding before reserving spending. The provider checks the actual image. Each image
reserves up to 5,000 input tokens in the current estimate. Send only images the user intends to share
with the selected provider. The whole body must fit the configured limit.

The older `output_format` field can replace `output_config.format`. Supplying both is an error.
Keep forms small and require each property. Collect the streamed text, wait for a successful end,
parse it once and validate the result in the app. Handle refusals, truncated answers and incompatible
forms before acting on any values. A trace describes the requested format, without certifying the reply.

See [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs),
[OpenAI structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs) and
[Gemini structured output](https://docs.cloud.google.com/gemini/platform/models/capabilities/control-generated-output).
The combined path has offline coverage. A live test needs separate cost approval.

## Calling it from a computer

You can call one app's models yourself. A computer cannot give Apple's proof, so Microsoft Entra ID says who you are. The optional [provider checks](#test-one-provider) use the same sign-in. On a Mac with tester access already configured, follow the [local guide](../../../local/gateway/README.md#check-one-provider-from-a-computer) and skip the Azure setup below.

Two things must both be true of the token. The Azure CLI asked for it on your behalf, which is the scope `Gateway.Test`. And you were given the role `Gateway.Tester`. Only whoever first deployed `ai-gateway-foundation/` with it is given it.

To set up the original computer sign-in on Azure, get approval for each deployment in order.

1. `make deploy WHAT=ai-gateway-foundation` makes the registration and gives you the role.
2. `make deploy WHAT=services/ai-gateway`, if the live version does not have `tester.py` yet.
3. Add `tester` to `ai-gateway/terraform.tfvars`, then `make deploy WHAT=ai-gateway`.

Then sign in for it once, from the top folder:

```shell
az login --tenant "$(terraform -chdir=ai-gateway-foundation output -raw tenant_id)" --scope "$(terraform -chdir=ai-gateway-foundation output -raw tester_token_scope)"
```

After that, `az account get-access-token --scope <the same>` returns a token for about an hour. Send it where a phone sends its own, to `/ai-gateway/anthropic/v1/messages` or `/status`. Let a program read it. Do not print it or paste it into a command.

What a tester spends:

- It has a daily limit of its own (`day_usd`), so tests do not use up the app's day.
- The limits for one install count as well, so a `day_usd` above `INSTALL_DAY_USD` changes nothing.
- It shares each lab's monthly limit with the phones.

Its traces are in the app's experiment, with `app` = `tester`.

**Closing it.** Remove `tester` from the settings and run `make deploy WHAT=ai-gateway`. Taking the role away in Entra also works, but a token that was already given out lasts until it runs out.

### Test one provider

The optional `GATEWAY_TESTER_MODELS` setting takes a [JSON map](../../../local/gateway/tester-models.example.json).
Choose either or both names. `test-gemini` selects a priced `google/` model and `test-openai`
selects a priced `openai/` model from [the price list](../service/prices.py). The Mac reads
the private file at startup. Another host can supply the same JSON as an environment variable.
Leave the setting absent to keep the existing behavior. An empty map, duplicate name, overlap
with any phone model name, unknown price, missing provider configuration or missing tester
experiment blocks validation. Keep these names out of phone and credit routes.

On the Mac, normal [delivery](../../../local/gateway/DELIVERY.md) sends no model requests.
Use `make gateway-deliver-tested` to request specific checks before reconnecting, or
`make gateway-tester-send` for one check of the installed release. The command checks the model
against its preview using `X-Gateway-Test-Model`. This optional header can only reject a
mismatch. The server always selects the model from its own settings.
With approval for **one paid call**, the signed-in tester sends this JSON to the existing
`POST /ai-gateway/anthropic/v1/messages` address. Keep the authorization header in memory.

```json
{
  "model": "test-gemini",
  "stream": true,
  "max_tokens": 64,
  "messages": [{"role": "user", "content": "Reply with the word Ready."}]
}
```

For a separately approved OpenAI check, change only the model name to `test-openai`.
These names accept one user message with 1–256 plain text characters and 16–128 output
tokens, subject to the gateway's lower limits. Extra fields, tools and images are refused.
The same spending checks run before dispatch. This is a standard request to one provider.
It cannot fall back to another, and it can use paid funds even if another provider has credit.
The provider's monthly counter is shared with phone traffic.

Look for streamed answer text and a final `message_stop`. After the reply check the saved
record from the top folder. Use UTC so that local and archived times agree.

```shell
TZ=UTC make query OFFLINE=1 SQL="select time, provider, model, outcome, usd from calls where origin='local' and app='tester' and feature='test' order by time desc limit 5"
```

Expect the chosen provider and `ok`. If the trace is missing, check `make gateway-logs`
for `trace_failed`. A missing trace or interrupted reply may still have cost money.
Never resend automatically. A 401 means check the sign-in, a 404 means check which names
are enabled for that caller, and `gateway_cap_reached` means stop at the spending limit.

## Answers the phone gave itself

An answer from the phone's own model never passes through here. The app may report afterwards how it went, at most 20 answers in one request and one request a minute:

`{"id": "<32 hex letters>", "at": 1798300000, "feature": "reminder", "outcome": "ok", "verdict": "kept", "total_ms": 640, "input_tokens": 210, "output_tokens": 35, "os": "27.3"}`

- The first four are required. `outcome` is `ok`, `failed`, `timeout`, `cancelled` or `fallback`. `verdict` is `kept`, `edited` or `rejected`. The features are in [usage.py](../service/usage.py).
- **No text.** Anything that is not one of the listed words or a number is ignored. For captured lines and note tags the times and token counts are dropped too, because they could hint at what was written.
- A report becomes a trace called `device.call`. It touches no spending limit, because no model is called.
- `204` means received, not kept: a report that cannot be written is lost, like a trace. The same `id` may be sent twice, and `make query` counts it once.

## What the answers mean

Errors use Anthropic's shape: `{"type":"error","error":{"type","message"},"request_id"}`. The first word of the message tells cases apart.

| What happened | Status | Message starts with |
|---|---|---|
| Session missing, over or replaced | 401 | |
| Key not registered | 401 | `gateway_unknown_key` |
| Install turned off | 403 | `gateway_revoked` |
| A spending limit is used up | 429 | `gateway_cap_reached` |
| Too many requests, or too many new installs today | 429 | |
| The lab is busy | 429 or 529 | `provider google is busy` |
| The gateway, its records or the lab cannot be reached | 500 to 504 | `gateway_unavailable`. When it was the lab: `gateway_unavailable: provider google refused` (it said no) or `did not answer` |
| The picked model (`X-Gateway-Model`) is not in `GATEWAY_CHOICES`, or the feature runs on credit | 400 | `gateway_model_not_offered` |
| The picked model cannot do what was asked | 400 | `gateway_model_unsuitable` |
| The answer stopped early, inside a 200 stream | an `error` event | `gateway_stream_cut` |
| The request itself is refused | 400, 404, 408 or 413 | |

Why a request was refused is in the log, not in the answer: [LOGS.md](LOGS.md).

## How one call goes

1. The request limit, then the token. One read of the device's row says who it is and whether it is turned off. A tester's token is checked against Microsoft's public keys instead.
2. The body is checked against a list of what the apps send. Web search, a second model, fast mode and other options that change the price are refused, and so are numbers of 1e15 and above or very close to zero.
3. The most the call could cost, measured on the bytes that will be sent, is added to four counters in one step. If any would pass its limit, the call is refused.
4. The call goes to the lab of the chosen model, and the answer is passed on as it arrives. For OpenAI's models the request and the answer are translated on the way: see below.
5. When the final count arrives, the difference is given back. Then the last event is sent.
6. After the answer, the gateway tries to write one trace to the configured experiment. Errors count as `trace_failed`. Missing telemetry never authorizes extra spending. A word from the lab outside the list becomes `other`.

A call is never sent twice. If the phone hangs up or the answer is cut before the final count came, the full reserved amount stays charged. If the records cannot be updated, the gateway tries again three times in the next half minute.

When Azure stops the container, running answers get 15 more seconds. Then they end with `gateway_stream_cut`.

Limits start again at midnight UTC, and monthly limits on the 1st.

## Models from other labs

The apps always speak Claude's format. For `openai/...` and `foundry/...`, [`responses.py`](../service/responses.py) writes the request in OpenAI's Responses format and turns the answer back into Claude's events. What differs from Claude:

- `temperature`, `top_p` and `top_k` are left out, because reasoning models refuse them.
- The model's thinking is not passed on. After it uses a tool, it starts thinking again.
- An answer in a form follows OpenAI's strict rules, so a field that may be missing arrives as `null`. Apple's decoder takes that as missing. A form those rules do not allow is still asked for, without a guarantee.
- A tool's input follows its form without a guarantee, as with Claude.
- `max_tokens` must be at least 16.
- OpenAI is told not to store the call, and to use its standard speed, whatever the project's setting is.

For `google/...`, [`gemini.py`](../service/gemini.py) does the same in Google's generateContent format. What differs from Claude:

- `temperature`, `top_p` and `top_k` are left out here too, and the model's thinking is not passed on.
- Gemini signs its tool calls and refuses the next request without that signature. It travels inside the tool call's ID, so an app must send the ID back unchanged. A call made by another lab's model is marked as unsigned, which Google allows but says can lower the quality.
- Thinking counts towards `max_tokens`. A low limit can end the answer before it starts.
- Pictures must be JPEG, PNG or WebP. GIF is refused.
- Google ignores the parts of a form it does not know, so an answer can be looser than the form.
- Calls go to Google's `global` location, which is the cheapest and has every model. Google may handle them in any country, and by default keeps them in a cache for up to 24 hours. Its terms also let it log prompts to look for abuse.

## Settings

With `GATEWAY_APPS` unset the gateway is off and its paths answer `404`. The settings for signing in to Anthropic, Azure and Databricks are in [service/README.md](../service/README.md).

| Name | Default | What it is |
|---|---|---|
| `GATEWAY_APPS` | off | JSON, one entry per app: `{"play": {"app_id": "TEAMID1234.com.example.play", "models": ["play-planner"]}}`. Optional per app: `day_usd`, `trace_experiment` |
| `GATEWAY_ALPHA_APPS` | off | Optional map from an existing app name to its exact signed Alpha identity on the same Apple team. See [sharing a budget](../../../local/gateway/README.md#share-a-phone-apps-budget-with-alpha). |
| `GATEWAY_TESTER` | off | JSON, written by Terraform: what a token from Entra must say, whose models it opens (`app`) and its daily limit (`day_usd`). See [above](#calling-it-from-a-computer) |
| `GATEWAY_TESTER_MODELS` | off | Optional [tester-only model choices](#test-one-provider) for short provider checks |
| `ANTHROPIC_MODEL` | required | The model behind every logical name, from any lab. It must have a price in `service/prices.py` |
| `GATEWAY_CHOICES` | none | JSON list, the models a person may pick in an app: `["claude-haiku-5-5", "openai/gpt-6-luna"]`. Each needs a price and a name in `service/prices.py` |
| `GATEWAY_MODELS` | none | JSON, to give one logical name another model: `{"play-planner": "openai/gpt-6-luna"}` |
| `FOUNDRY_ENDPOINT` | none | `https://<account>.openai.azure.com`. Required when a chosen model is in Foundry |
| `GOOGLE_PROJECT_ID`, `GOOGLE_WIF_AUDIENCE`, `GOOGLE_WIF_PROVIDER`, `GOOGLE_SERVICE_ACCOUNT` | none | How to sign in to Google, from `gcp/`. Required when a chosen model is Google's |
| `SPEND_STORAGE_ACCOUNT`, `SPEND_TABLE` | required | The Azure table for devices and spending |
| `INSTALL_DAY_USD`, `INSTALL_MONTH_USD` | 1, 10 | Limits for one install of one app |
| `APP_DAY_USD` | 5 | Limit for one app, all installs together |
| `PROVIDER_MONTH_USD` | 90 | Limit at each lab, counted apart, so three labs can reach three times this. Below the US$100 set at Anthropic. OpenAI's own limit is set in its project, and Google's in `gcp/` |
| `NEW_INSTALLS_PER_DAY` | 20 | For each app |
| `MAX_OUTPUT_TOKENS`, `MAX_BODY_BYTES` | 16000, 8000000 | The largest request |
| `DATABRICKS_HOST`, `DATABRICKS_TRACE_EXPERIMENT_ID` | none | Where traces go. No experiment means no traces |
| `TRACE_ENVIRONMENT`, `TRACE_EDITION` | dev, personal | Two of the tags on every trace |
| `GATEWAY_DEPLOYMENT` | azure | The local launcher sets `local` for the `gateway_host` tag |
| `GATEWAY_TRACE_STORE` | databricks | The local launcher sets `postgresql` and supplies per-app experiments |

Filter by `app`, `feature`, `logical_model`, `provider`, `model`, `outcome`, `app_version`, `build`,
`cap`, `environment`, `edition`, `gateway_host`, `route`, `prompt_cache`, `input_kind` or `output_format`
where present. Phone reports can also carry `source`, `verdict` and `os_version`. MLflow's user field
holds a scrambled install ID. Treat it as private. The gateway excludes prompts, images, schema
contents, outputs and credentials. [Reading the timings](../../../docs/TRACES.md#read-a-slow-call).

- `outcome` is `ok` only when the answer ended by itself. Otherwise it is the reason, such as `max_tokens`, `refusal` or `phone_left`.
- `build` comes from the header `X-Gateway-Build`, such as `20261226.259`. Anything of another shape is `unknown`.
- `cap` is there when a spending limit refused the call (`outcome` is `cap_reached`). At most one such trace is written per install per minute.
- `gw.cost_basis` is `real`, or `reserved` when the real price never came. Then there is no cost, because the reserved amount is a ceiling and not a price.
- The spend table keeps totals. The row of one call holds no amount, install or time, and cannot be matched with a trace.

What stays possible: the limits need exact totals. Someone who can read the table can see what one call cost if it was an install's only call that day, or by looking before and after it. The time of the last change to a total is also there, set by Azure.

Apple team and bundle IDs are settings, never code: the image, and so the service code in it, is public.

## Turning one install off

Set `revoked` to true on its row in the table (partition `install`; the row's name starts with the `install` value in the trace). It takes effect on the next call. There is no command for this yet.

## Request limits

Each minute: 30 sign-in requests and 60 other requests from one address, and 60 from one install. The totals for everyone together are 3,000 sign-in requests, 20,000 other requests, and 600 from signed-in installs.

## Rules that must stay true

- **One copy.** Challenges and the request limits are kept in memory, so the container must run at most one replica. The spending limits do not depend on this.
- **Two ways in, and no others.** Phones: only TestFlight and App Store builds of the listed apps can register, so an Xcode build cannot use the live gateway. A computer: only a person with the tester's role, signed in with the Azure CLI, and only while `GATEWAY_TESTER` is set. Neither uses a key or a shared password.

## Not proven yet

- Live replies through the optional tester names. The original computer sign-in was verified with a streamed Claude call on the local host.
- That express mode waits 30 seconds between asking the container to stop and stopping it. That is the documented default for Container Apps.
- That a token is always at least one byte of text, which the worst-case price assumes. The labs do not state it.
- Which error Anthropic sends when the workspace's own monthly limit is used up. Its page says a plain 400, which the app sees as a refused request.

- Pictures, tools and answers in a form from OpenAI's or Google's models. Only a short text question was tried.
- What a picture costs on OpenAI's newest models. Its table stops at GPT-6 Astra and GPT-5.6. The gateway sets aside 5,000 tokens for each, and charges what the lab counts.

## Not built yet

`/feedback`, the weekly copy of traces to the Mac, a command to list and turn off installs, alerts, Apple's fraud check (the receipt it needs is stored).

## Optional private host

The live Azure configuration remains the default. The [portable host guide](../../../local/gateway/README.md)
describes a separate, opt-in release of this package. Only that private origin sets
`GATEWAY_CLIENT_ADDRESS=cloudflare` and `GATEWAY_TRACE_STORE=postgresql`. It has its own identity
endpoint. The Azure deployment keeps its managed identity, last forwarded address and Databricks
experiments. No public route opens the identity endpoint, diagnostic probes or MLflow.

[Credit routing](../../../local/gateway/CREDITS.md) is opt-in per logical model. A fallback can
be selected before a request is sent. The device, app and provider limits still apply.
