# What costs money

While nobody uses it, everything here should cost next to nothing. Cost comes from waking things up. These rules are for people and for coding agents, in this repo and in the apps that use it.

## Use the free way first

| To do this | Free | Costs money |
|---|---|---|
| Look at AI calls, tokens, cost or feedback | `make query` here, on a copy that keeps itself fresh ([TRACES.md](TRACES.md)) | SQL on a Databricks warehouse, `databricks experimental aitools tools query`, MLflow's `search_traces` on these tables, the trace pages, dashboards, Genie |
| Find out why a request failed | `make logs` ([LOGS.md](../services/ai-gateway/docs/LOGS.md)). Azure keeps these logs inside its free 5 GB a month, with a daily limit | |
| Get newer traces | Nothing to do: `make query` fetches them, at most hourly. `make sync` does it now | The same as above |
| See which tables and columns there are | `databricks tables list` and `tables get` | `DESCRIBE` or `SHOW` sent as SQL |
| Test code that calls a model | Offline tests with a stand-in | A real call, an eval run, a judge |
| Check infrastructure | `make check`, `make plan` | `make deploy`, when it adds something that does not sleep |

## Ask before you

- start a warehouse, cluster, job, pipeline, notebook, app or serving endpoint, or run a command that does;
- run an eval, a judge or any batch of model calls. Say how many calls, which model, and about how much;
- put anything on a schedule that uses paid compute or a model;
- create something that costs money while idle: a virtual machine, a gateway or private endpoint, a database that never pauses, a container with a minimum of one copy.

A yes covers that one run, not the next one.

## When paid compute is needed

- Say first why the free way will not do, and roughly what it costs.
- Put all the questions into one run. A warehouse is paid for from waking until 5 minutes after the last query, so ten queries spread over an hour can cost far more than ten at once.
- Never use a warehouse to check whether something works, or in a loop that waits for a result.
- Stop what you started, and say so.

## What is capped

Azure's logs have a daily limit in both places that keep them: 0.1 GB for the gateway and 0.05 GB for the web apps. Together that is at most 4.7 GB a month, under the 5 GB Azure gives free.

The gateway stops each device, app and AI provider at a limit ([GATEWAY.md](../services/ai-gateway/docs/GATEWAY.md)). Databricks and Azure have no such stop here, so these rules are the only guard.

## Gateway trace maintenance

Databricks can run paid background jobs even when the gateway is asleep.
In [the gateway schema](../ai-gateway/databricks.tf), `enable_predictive_optimization = "DISABLE"`
opts out of [predictive optimization](https://learn.microsoft.com/en-us/azure/databricks/optimizations/predictive-optimization).
Existing and new tables that inherit this setting skip those jobs. Other schemas keep their own settings.
Trace collection and retention settings stay the same. Old files can accumulate and reads may slow down.

To check without starting a warehouse, sign in with the workspace CLI profile and run
`databricks schemas get platform_dev.ai_gateway_traces -o json`, then
`databricks tables list platform_dev ai_gateway_traces -o json`.
Look for `DISABLE` in `effective_predictive_optimization_flag.value` on the schema and each managed table.
A table can say `INHERIT` and still be effectively disabled. If a table says `ENABLE` in the effective
field, check for a table override. Views have no flag.

To restore the parent default, set the schema option to `INHERIT` and update the matching test
after cost approval. Review the plan for a single in-place schema change. Stop on any replacement
or deletion. Rebuilding the schema can erase trace history.

## Container CI

One [manual worker](../ci-jobs/README.md) reserves 15 minutes even on failure.
The local pilot limits reservations to 750 minutes a month. Azure shares the
free allowance with all apps and meters usage separately. Stay on the Mac
when the balance is unknown. Never treat the local limit as a billing cap.
