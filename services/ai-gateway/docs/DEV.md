# The gateway on your own machine

For building an app against the gateway without Azure, a lab or a real iPhone. The app and the gateway stay on the Mac and nothing costs money. Whether the model does too is up to Ollama: see [Keeping it on this machine](#keeping-it-on-this-machine).

| | Development | The real one |
|---|---|---|
| The app | a Debug build in the iOS Simulator | a TestFlight or App Store build on an iPhone |
| The gateway | `make dev`, at `http://127.0.0.1:8080` | the container in Azure |
| The model | Ollama on the same Mac | Claude, OpenAI, Foundry or Gemini |
| Sign-in | whoever asks, from this machine (or [your own iPhone](#from-your-own-iphone)) | Apple's App Attest |
| Limits and counters | in memory, gone when it stops | the table |
| Records | lines in `.dev/records.jsonl` | traces in Databricks |

## Start it

```bash
ollama pull llama3.1:8b
```

```bash
make dev
```

Stop it with Ctrl-C. `PORT=8099 make dev` uses another port.

## Use it from an app

A Debug build of the app in the iOS Simulator, launched with the argument `-gateway.dev.port 8080`, talks to this gateway and signs in at `/dev/session`. The app's own README says where to switch its gateway route on. Without the argument, and in every Release build, the app does not know this gateway exists.

Tried on 26 December 2026 with BotLane's three built-in checks: all three passed, with `llama3.1:8b` for the two short structured answers (about 1 second each once the model is loaded) and `qwen3:14b` for the longer free-text one (about 14 seconds). `llama3.1:8b` got that one wrong, which is what `DEV_MODELS` is for.

## Settings

All optional, read from the environment when it starts.

| Setting | What it does | When unset |
|---|---|---|
| `DEV_MODEL` | The Ollama model that answers | `llama3.1:8b` |
| `DEV_MODELS` | Another model for one feature, as JSON: `{"my-app-ask": "qwen3:14b"}` | every feature gets `DEV_MODEL` |
| `OLLAMA_URL` | Where Ollama listens. Only `http` on this machine is accepted | `http://127.0.0.1:11434` |
| `DEV_RECORDS` | The file the records go to | `.dev/records.jsonl` |

## Keeping it on this machine

The gateway only ever calls Ollama on this machine. Ollama itself can pass a request on to its own servers when the model named is one it hosts (a "cloud" model). To rule that out, switch that part of Ollama off: set `OLLAMA_NO_CLOUD=1` for Ollama, or put `{"disable_ollama_cloud": true}` in `~/.ollama/server.json`, and restart it (Ollama's FAQ, "How do I disable Ollama's cloud features?", read on 26 December 2026). As a second guard, `make dev` refuses to start with a model whose name holds "cloud", which is how those models are named today; Ollama's pages do not promise that name, so do not rely on this guard alone.

## From your own iPhone

```bash
make dev-phone
```

This is `make dev`, reachable by your own iPhone through Tailscale, for what a Simulator cannot show. It needs the Tailscale app on the Mac and on the phone, signed in to the same account, with MagicDNS and HTTPS certificates switched on in Tailscale's admin console. It:

1. starts Tailscale if it is off. If something on this Mac is shared with the public internet (a "funnel"), starting Tailscale opens that again, and it lists it;
2. shares the gateway on your tailnet, over https on port 8444 (`HTTPS_PORT` changes it), and prints the address. The app's README says where that goes;
3. lets only your own Tailscale login sign in. Tailscale puts the login on each request and removes one that a caller made up. A device somebody shared with you, a tagged device and anything from the public internet get a 404.

If the app says the gateway couldn't be reached while Tailscale says Connected on the phone, check these on the phone:

- **iCloud Private Relay**: switch it off (Settings, your name, iCloud, Private Relay). On 27 December 2026 nothing from the phone reached the Mac with it on, and the checks got through once it was off.
- **Use Tailscale DNS** is on, in the Tailscale app's DNS settings.

BotLane's sprint brief needs the larger model (see above), so start it with `DEV_MODELS='{"botlane-sprint":"qwen3:14b"}' make dev-phone`.

Ctrl-C ends the gateway and the sharing, and switches Tailscale off again if this started it. Nothing else you share is changed. Every request still comes to `127.0.0.1` on the Mac, and the model is still Ollama there.

## What is the same and what is not

It is the real gateway's code (`service/`) with three parts swapped and one added, all in `dev/`:

- **The model.** The app still sends Claude's Messages request and still gets Claude's events back. In between, `dev/ollama.py` turns the request into a call to Ollama's chat completions path and turns the reply back. The form an answer must have (`output_config.format`) is passed on, so structured answers work. Tools are refused: the apps do not use them. Thinking is switched off, because a thinking model on a laptop is too slow for the apps' time limits.
- **The table** is memory. Any app name and any feature name is accepted, so a new feature needs no change here.
- **The traces** are a file with the same fields, one line of JSON for each call and each on-device report. A call costs 0.
- **Added: `POST /dev/session`.** Send `{"app": "<name>", "install": "<64 hex digits>"}` and get the same answer as `/session`: a token for 15 minutes. It asks for no proof, because Apple gives the Simulator no way to prove anything. It answers only requests that come from this machine, and with `make dev-phone` those from your own devices.

Everything else is the same code: the checks on a request, the errors, the limits, the records and `/status`, `/usage`.

## Why this cannot reach the real service

- The container image is built from `service/` only, so `dev/` is never copied into it. A test checks this, and checks that nothing in `service/` imports `dev/`.
- The extra sign-in is a path of the dev app only. The hosted app answers it with 404; a test checks.
- `make dev` and `make dev-phone` listen on `127.0.0.1` only.

## Not covered

The TestFlight and App Store builds cannot use this; only Debug builds know it exists. Speech (`/ai-gateway/tts/v1/speak`) is off. Answers from a small local model are worse than the real ones, so this is for building and for trying a flow, not for judging quality.
