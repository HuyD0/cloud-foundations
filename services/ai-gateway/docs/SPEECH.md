# Reading a Daily Drill answer aloud

A phone with a downloaded English Premium voice speaks locally. The Google route is optional.
It makes audio for one finished reply after the learner agrees. It does not answer questions.
The phone never needs a Google credential. There is no automatic switch to a paid voice.

## What the app sends

Use an ordinary App Attest session for the registered Daily Drill app. Send a bearer token and
a JSON object containing only `text` to `POST /ai-gateway/tts/v1/speak`. The text must be
nonblank and no longer than 3,000 UTF-8 bytes. The app should leave code and partial replies
on screen. It should never include the question or conversation history. A reply can itself
repeat something personal. Let the learner read the reply before sharing it.

A successful response contains MP3 audio marked `no-store`. A 429 means the voice is limited.
For any error, keep the text available. Never retry synthesis automatically. This route sends
plain text to [Google's synthesis endpoint](https://cloud.google.com/text-to-speech/docs/reference/rest/v1/text/synthesize).
It uses the fixed [Chirp 3 HD voice](https://cloud.google.com/text-to-speech/docs/chirp3-hd)
`en-US-Chirp3-HD-Charon`. Audio starts after the file arrives. No question, installation ID or
prior turn goes to Google in a separate field. The service does not log the text or save
the recording. Its usage rows record dates and byte counts.

## Keeping usage below the free allowance

[Google's pricing](https://cloud.google.com/text-to-speech/pricing) lists a monthly
allowance of one million characters for Chirp 3 HD and bills for overages. The service
charges each plain-text UTF-8 byte as at least one character. Spaces count. The limit is
at most 900,000 bytes across all installations in the last 33 UTC dates, including today.
The longer window covers calendar months even when Google's billing day and UTC differ.
There is no sudden reset on the first of the month. Speech and text share phone request throttles.
The Google speech counter has no effect on the dollar limits for model calls.

The existing Azure table keeps the totals in the `drill_speech` partition. A single
conditional transaction reserves space for both the installation and everyone together.
The daily limits are 20,000 bytes per installation and 100,000 for the app. Each
installation has at most 300,000 bytes in the same 33 dates. A reservation stays spent
after a timeout, cancellation or an upstream synthesis error. A failed token exchange uses no speech allowance. If the store is
unavailable, the service refuses speech. Unused capacity returns as old dates expire.

## Setup and shutdown

Leave the feature off unless the owner has approved the billing setup and deployment.
Confirm the free allowance and any earlier usage on the billing account. Reserve a dedicated
share for this route and isolate it from other callers. Google requires billing and may
charge for other usage. A budget alert does not stop calls. Azure hosting and storage have
separate prices. The service cannot see usage that bypasses this ledger. Use one persistent
table across replicas and deployments. Never clear, replace or roll back its rows while they
cover active usage. After a loss of accounting data, keep speech off until the allocation is
known to be unused again.

Use [workload identity federation for Azure](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-other-clouds).
Pin the issuer, tenant, audience and specific managed identity. Permit that principal to
impersonate the speech service account. It is separate from the Gemini service account.
Both use the same Google Cloud project and billing account. Gemini model usage has a
separate price and does not consume the Chirp 3 HD character allowance. Other Chirp 3 HD
calls on that billing account may consume it. The service exchanges the
Azure token with [Google STS](https://cloud.google.com/iam/docs/reference/sts/rest/v1/TopLevel/token)
and requests a [short-lived access token](https://cloud.google.com/iam/docs/reference/credentials/rest/v1/projects.serviceAccounts/generateAccessToken).
The identity exchange and synthesis still need a live check before an iPhone rollout.

Check the billing report for the Chirp 3 HD SKU and inspect other projects before enabling this.
A [Google spend cap](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps)
on Vertex AI does not cover Cloud Text-to-Speech. Usage outside this gateway shares the
allowance. Stop this route if another consumer draws from that share.

1. Deploy the reviewed service first. The route returns 404 without its settings.
2. In the private settings for `gcp/`, set `enable_drill_speech = true`. Plan and deploy that
   folder. It enables the API and grants only the gateway identity access to a separate account.
   Its only project permission is [serviceusage.services.use](https://cloud.google.com/docs/quotas/set-quota-project).
3. In the private settings for `ai-gateway/`, set
   `drill_speech = { app = "your-app", limit = 900000 }` with the registered app name.
   Inspect the plan before deploying. Verify that the active revision rejects a request
   without a phone session and that the spend table did not change.
4. To stop speech, remove `drill_speech` and deploy the gateway settings. Then switch off
   `enable_drill_speech` in Google and deploy that change. Keep the usage table.

Terraform supplies these settings. Keep real values outside the repository.

| Variable | Meaning |
|---|---|
| `DRILL_SPEECH_APP` | The Daily Drill entry in `GATEWAY_APPS`. It must allow `daily-drill-coach`. |
| `DRILL_SPEECH_PROJECT` | The Google Cloud project that accounts for speech usage. |
| `DRILL_SPEECH_AUDIENCE` | The Azure application ID URI for the speech exchange. |
| `DRILL_SPEECH_PROVIDER` | The full Google workload identity provider audience starting with `//iam.googleapis.com/projects/`. |
| `DRILL_SPEECH_ACCOUNT` | The numeric unique ID of the Google service account. |
| `DRILL_SPEECH_LIMIT` | The reserved free share in bytes, up to 900000. Omit or use 0 to turn speech off. |
| `DRILL_OPENAI_VOICE_MONTH_USD` | Whole US dollars per UTC month for optional OpenAI speech. The default is zero. |

Check all replicas after a configuration change. To stop the route immediately, disable
the dedicated provider permission as well as turning the limit off across deployments.
A new build of the iPhone app also needs the speech route explicitly enabled. The default
app still works without the gateway.

## Optional OpenAI voice

**Leave this at zero for free voices only.** The phone prefers a downloaded Premium voice.
Otherwise it asks before trying Chirp. When the shared Google allowance cannot cover a
reply, the usual result is still text. Only the 33-day total leads to a paid offer. A network
failure, a Google error, the app's daily limit or a phone's own limit never does.

The gateway and the phone must both support the offer. Older clients ignore it. To allow
offers after the owner approves spending, set `openai_voice_month_usd` in the private
`drill_speech` object to the approved whole monthly dollar amount. Plan and deploy the
gateway settings. Omit the field or set it to zero and deploy again to stop new OpenAI
voice calls. Keep the ledger. This change leaves the Google allocation and the model that
answers questions alone. No new service, subscription or permanent credential is needed.

### One decision for one reply

1. A 429 from the Google route can include `X-Drill-Realtime-Offer` with 32 lowercase
   hexadecimal characters. The gateway first checks that the paid limits have room.
   With no offer the phone keeps the text. It must never infer permission from a 429.
2. The phone asks separately whether OpenAI may generate an AI voice for this reply.
   The app pays. The phone is responsible for recording the learner's choice in its
   current screen state. The gateway can check the offer and phone session, but cannot
   observe a button tap.
3. Only after the learner agrees, send the same JSON and offer header to
   `POST /ai-gateway/tts/v1/realtime` with a valid phone session and `Accept: audio/wav`.
   One offer works once, for the same installation and text, for up to 90 seconds. A
   newer offer for that phone replaces it. Offers live in memory on the single instance.
   A restart or a different instance can invalidate one. Never log or persist the header.
   The text can be at most 2,000 bytes. A longer reply gets no offer, because its reading
   could reach the output limit: the full hold would be counted with nothing to play.
4. The gateway checks the Google allowance again and reserves the maximum cost before
   requesting a reading. If the free voice fits again, it refuses the paid request.
   The phone makes no automatic retry. Errors and cancellation leave the text available.

### Audio and accounting

The gateway uses its existing OpenAI identity. A new [WebSocket](https://developers.openai.com/api/docs/guides/voice-websockets?voice-api=realtime)
carries one [Realtime response](https://developers.openai.com/api/docs/guides/realtime-conversations)
for the finished text. There is no microphone input, conversation history or tool use.
The phone receives a single WAV file after completion. If the transcript differs beyond
whitespace, or the audio is incomplete, nothing plays. This check can reject a harmless
punctuation change. A transcript cannot guarantee perfect pronunciation.

[GPT-Realtime-2.1 mini pricing](https://developers.openai.com/api/docs/models/gpt-realtime-2.1-mini)
lists $0.60 per million text input tokens, $2.40 for text output and $20 for audio output.
At those rates the entire 128,000-token input window and the 4,096-token response limit
fit within a $0.16 reservation. Recheck prices, the [request format](https://developers.openai.com/api/reference/resources/realtime/client-events)
and the limits before enabling the feature or changing models.

The ledger checks the phone's daily and monthly limits, the app's daily limit, the
OpenAI provider's monthly limit and the separate monthly voice limit in one transaction.
Any limit can stop a call. A failure before sending the generation request releases the
hold. A completed response with valid usage counts at the reported token rates even if
the transcript is rejected. After sending, missing or uncertain usage keeps the full
hold. Each accepted offer writes one `call` line and one trace with `feature=read_aloud`
([LOGS.md](LOGS.md)), and never the text. The ledger covers calls through this gateway only. It is separate from a provider bill.

Offline tests use a local WebSocket and simulated events. Before rollout, verify that the
federated token works on the Realtime endpoint, the account can use this model, a real
reading passes the transcript check and the reported usage agrees with the ledger. This
requires a separately approved paid test. Never send a learner's reply for that test.
