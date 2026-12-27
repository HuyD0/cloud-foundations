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
The separate speech counter has no effect on the dollar limits for model calls.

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

Check all replicas after a configuration change. To stop the route immediately, disable
the dedicated provider permission as well as turning the limit off across deployments.
A new build of the iPhone app also needs the speech route explicitly enabled. The default
app still works without the gateway.
