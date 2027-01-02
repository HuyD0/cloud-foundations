# Finding out what went wrong

For a Mac gateway update, start with [delivery recovery](../../../local/gateway/DELIVERY.md#when-a-check-fails)
and `make gateway-logs`. For Azure, use these commands from the top folder.

```shell
make logs                     # what went wrong in the last day
make logs SINCE=7d            # in the last seven days; h for hours, 30d at most
make logs ALL=1               # the good calls too
make logs ID=gw_<32 letters>  # everything about one request
```

It needs `az login` and `.env.deploy` ([DEPLOY.md](DEPLOY.md)). It only reads. New lines can take a few minutes to reach Azure, so it also asks the running container.

Every answer to a phone carries its request ID, in the `X-Request-Id` header and in the body of an error.

## The lines

| Line | Means |
|---|---|
| `call` | A request that got as far as the model. `outcome=ok` is an answer that ended by itself; `max_tokens` and `refusal` did not. `feature=read_aloud` is the [paid voice](SPEECH.md#optional-openai-voice), below |
| `refused` | Turned away before that. `step` says where, `reason` says why |
| `cap_reached` | A spending limit is used up. `cap` names it |
| `usage` | The app reported answers of the phone's own model. `taken` and `ignored` count them |
| `registered` | A new install signed up, or an old one did so again |
| `store_failed`, `settle_failed`, `unsettled` | The spending records could not be reached |
| `not_configured` | A setting is missing or wrong. It names the setting, never the value |
| `internal_error`, `trace_failed`, `warm_failed` | A fault of the gateway, or of what it depends on |

## The paid voice

A `call` line with `feature=read_aloud` is one reply the learner agreed to have read. With `cost_basis=reserved`, the limits count the full US$0.16.

| `outcome` | Means |
|---|---|
| `ok` | The audio was sent |
| `sign_in_refused`, `connection_refused` | OpenAI turned the connection down. Nothing was counted |
| `incomplete` | OpenAI stopped before the reply was read to the end |
| `changed_words` | The transcript differs from the reply, so nothing was played |
| `time_limit` | It took too long |
| `provider_error` | OpenAI sent an error, or something unexpected |
| `free_again`, `phone_left`, `not_set_up` | Stopped before OpenAI was asked. Nothing was counted |
| `store_failed` | The spending records could not be reached, so OpenAI was not asked. If an `unsettled` line follows, the full US$0.16 may still be held |

## An answer arrived but its trace is missing

For a local release, use `make gateway-check` and `make gateway-logs`. Local rotating logs keep
event names only. Check the app has a trace experiment, the private database bridge is up and the
release uses the intended store. For an Azure release check the experiment and writer permissions.
A successful provider sign-in says nothing about trace delivery. A trace failure never resends
the question. Use [the local reporting guide](../../../docs/TRACES.md) for checks without a warehouse.

The first event can be empty. Use `first_text_ms` for the wait for visible text. Tool-only answers
can lack this measurement. A missing `prompt_cache` label means no usable count was reported.

## Why a request was refused

| `reason` | Means | Usual cause |
|---|---|---|
| `no_session` | No token was sent, or not one of ours | The app did not sign in first. For a call from a computer: `tester` is not set, or the live version is older than it |
| `session_over` | The 15 minutes are up | Normal. The app should sign in and ask again |
| `session_replaced` | The token is not this install's newest | Two parts of the app signed in at once |
| `unknown_install`, `unknown_key` | The records do not have this install | The records were rebuilt. The app should register again |
| `revoked` | You turned this install off | |
| `app_removed` | The app is no longer in the gateway's settings | |
| `tester_token_over` | A computer's sign-in ran out | Normal. Ask the Azure CLI for a new token |
| `tester_token` | Not a token from Microsoft for this gateway | The wrong `--scope` was asked for |
| `tester_scope`, `tester_client` | Not asked for by a person through the Azure CLI | Another program, or a program signed in as itself |
| `tester_role` | The person does not have the role | Someone other than the owner tried, or the role was taken away in Entra |
| `tester_keys` | Microsoft's public keys could not be fetched | Try again in a minute |
| `model_not_allowed` | The app or the tester asked for a name that is not on its list | A new feature that was not added to `apps` |
| `too_many_address`, `too_many_install`, `too_many_new_installs`, `too_many_challenges` | A request limit | A loop in the app, or a stranger |
| `too_large`, `did_not_arrive`, `not_json` | The body | |
| `challenge`, `counter`, `environment`, `app` and other single words | Apple's proof did not hold ([attest.py](../service/attest.py)) | `environment`: the build did not come from TestFlight |
| A short sentence | What is wrong with the model request ([messages.py](../service/messages.py)) | The app sent something this gateway does not accept |

## What is not there

- **Questions and answers.** Only numbers and our own fixed words are written, and `make logs` prints only the fields on its list.
- **Failures on the phone before the gateway is reached.**
- **Some refusals during a flood.** Anyone on the internet can be refused, so at most 10 lines a minute are written for one reason and 60 for all.
- **Lines from after the daily limit** of 0.1 GB. Azure drops them until the next day.
