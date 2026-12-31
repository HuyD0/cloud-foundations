# Querying the AI traces on the Mac

The gateway attempts to record each model call in MLflow. The cloud copy uses Databricks and the
optional local gateway uses PostgreSQL. Reading the local copy avoids starting a paid SQL warehouse.
Check for missing traces before interpreting totals. The spending table enforces actual limits.

```shell
make sync                     # copy everything now
make query                    # which tables there are
make query SQL="select app, count(*), sum(usd) from calls group by app"
make query OFFLINE=1          # use the copy as it is, without looking for new rows
make sync-auto                # look once a day, and fetch only when there are new rows
make sync-auto OFF=1          # stop doing that
```

`calls` has one row for each call through the gateway, and one for each answer of the phone's own model that the app reported (`source` is `gateway` or `on_device`): app, feature, lab, model, outcome, tokens, cost, app build and time. A call whose real price never came has no `usd`, and `cost_basis` says `reserved`. For answers on the phone, `verdict` says whether you `kept`, `edited` or `rejected` it, when the app knows. How each model does, by feature:

```shell
make query SQL="select feature, source, model, count(*) as calls, round(100 * avg((outcome = 'ok')::int)) as ok_pct, round(100 * avg((verdict = 'kept')::int)) as kept_pct, median(total_ms) as ms, sum(usd) as usd from calls group by all order by all"
```

The other tables are as Databricks has them, and hold details in `attributes`: `attributes['gw.app']::varchar`. The language is [DuckDB's SQL](https://duckdb.org/docs/stable/sql/introduction).

## How it works

[`tools/traces.py`](../tools/traces.py) asks Databricks for short-lived read access to each table's files and copies them into one file, `~/Databricks traces/traces.duckdb`. It signs in as you, through `az login` and the `platform-dev` profile. No key is stored, and no warehouse or other compute is started.

- **It fetches when there is something new, not because time passed.** The copy's row counts are the watermark. A query (at most once an hour) and the daily look compare them with Databricks, and fetch only the tables that have more. If nothing is new, nothing is copied. Counting reads the files too, so it is free.
- **Why not Databricks' own "last updated" time?** It does not move when rows arrive. The gateway's log in Azure would work as a watermark for calls through the gateway, but it does not see Daily Drill's own traces or any feedback.
- **`make sync` takes everything**, which also catches a changed row that a count cannot see.
- **Offline.** Without a network or sign-in, a query uses the last copy and says so.
- **All or nothing.** If a table cannot be read, the last good copy stays.
- **After a rebuild** Databricks has fewer rows. The last copy is then kept too, as `traces.before-<date>.duckdb`.
- **Daily look.** A Mac that is asleep does it on waking. If it fails, for example because `az login` ran out, macOS shows a notification. `sync.log` in the same folder says why.
- **Private.** Daily Drill's own traces can hold what a learner typed, so only your Mac account can open the folder. Never put a copy in this repository.

## Setting it up

Once for each metastore, by its owner. Both are free.

1. Catalog, gear icon, **Metastore**, **Details**: turn on **External data access**. By itself this lets nobody in.
2. Give yourself `EXTERNAL USE SCHEMA` on `ai_gateway_traces` and `drill_traces`. Owning a schema does not include it. After a rebuild of the schemas, give it again.

## What still starts a warehouse

The trace pages in Databricks, dashboards, Genie, and SQL run through the Databricks command line. Use `make query` for questions about the past, and the trace pages for a call from today.

## When the optional gateway is installed

The archive remains read-only during a query. The [local release](../local/gateway/README.md)
reads its own PostgreSQL-backed MLflow experiments through a private socket. A temporary view
combines those records and the historical archive, deduplicating phone reports across both.
`origin` identifies the store. `route` records a credit estimate or standard choice on new calls.
Older rows may have no value for a newer measurement. Neither field identifies a person.

```sh
make query OFFLINE=1 SQL="select origin, app, build, count(*) from calls group by all"
make gateway-credits
```

A failed local export stops a combined query to prevent showing an incomplete total. Restore the
bridge and check the gateway. The historical copy remains untouched. The report includes only
recorded traces, so corroborate any retirement decision with independent access logs.

## Read a slow call

One `gateway.call` covers the request through cleanup. A nested model span shows provider sign-in
and streaming, including time waiting for the phone to accept earlier pieces. A spending refusal has
no provider span. `device.call` is a phone report. The `calls` view counts only those two root names.
MLflow token totals appear on the model span once. Never sum tokens across raw child and parent rows.

| Signal | What it tells you |
|---|---|
| `preflight_ms` | Time for caller checks, input checks, routing and spending reservation |
| `first_event_ms` | From gateway entry until the opening event is ready. It can be empty |
| `first_chunk_ms` | From the provider operation's start until the first observed content, including reasoning or a tool call |
| `first_text_ms` | From gateway entry until the first nonempty text for the app. A useful approximation of time to first token. Phone display and network delay are outside this timer |
| `provider_ms` and `total_ms` | Provider operation and full request duration. Neither includes background trace delivery |
| `prompt_cache` | `hit` means the provider reused some input tokens. `miss` means it explicitly reported zero. Missing means unknown. A hit can still cost money |
| `input_kind`, `image_count` and `output_format` | Whether pictures or a JSON form were requested |

Compare the median and slowest 5% threshold within the same model, feature and input type. Show
sample size alongside rates. Count missing timings separately. Include refusals and failures when
reviewing reliability. For token reuse, divide summed cache reads by summed input on the **same**
known rows. Cached input already counts towards total input. A credit estimate is separate from cache use.

```sh
make query OFFLINE=1 SQL="select origin, provider, model, feature, input_kind, count(*) as calls, count(first_text_ms) as timed, median(first_text_ms) as p50_ms, quantile_cont(first_text_ms, 0.95) as p95_ms, round(100 * avg((prompt_cache = 'hit')::int),1) as hit_pct, round(100 * sum(cache_read_tokens) / nullif(sum(input_tokens) filter (where prompt_cache is not null),0),1) as reused_pct from calls where source='gateway' and outcome='ok' group by all"
```

The writer uses [MLflow model and token attributes](https://mlflow.org/docs/latest/genai/tracing/opentelemetry/attribute-mapping)
and selected [OpenTelemetry GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/model/gen-ai/registry.yaml).
The provider reports cache reads and writes separately. The first chunk uses seconds in OpenTelemetry.
The local view converts to milliseconds. These conventions are evolving. The gateway keeps its own
stable root names for historical reports. Speech and standalone login probes have no model span.
See [local retention and recovery](../local/gateway/README.md#local-trace-retention).
