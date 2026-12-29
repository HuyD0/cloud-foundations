"""One record per call in MLflow. Numbers and fixed words only.

The record is built from a list of allowed fields, so request or reply text has
no way in. MLflow's automatic capture is never switched on: it records text.

A trace is written after the reply has been sent, and a failure is only noted
in the log. MLflow takes the first few seconds to load, which is another reason
to do it afterwards.
"""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from . import providers
from .tokens import Tokens

# MLflow would otherwise report its own use, and fetch a price list from GitHub.
# It reads these when it loads, which is later, on the first trace.
os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
os.environ["MLFLOW_MODEL_CATALOG_URI"] = ""

FIELDS = (
    "request_id", "lab_request_id", "app", "app_channel", "install", "feature", "logical_model",
    "provider", "model", "outcome", "status", "stop_reason", "input_tokens", "cache_read_tokens",
    "cache_write_tokens", "output_tokens", "cost_micros", "cost_basis", "first_event_ms",
    "first_text_ms", "first_chunk_us", "provider_offset_us", "provider_us", "requested_model",
    "prompt_cache", "image_count", "input_kind", "output_format",
    "total_ms", "app_version", "build", "cap", "source", "verdict", "os_version", "route",
)  # fmt: skip


def only_listed(record: dict[str, Any]) -> dict[str, Any]:
    """Keep the listed fields, and only short words and whole numbers."""
    kept: dict[str, Any] = {}
    for name in FIELDS:
        value = record.get(name)
        if isinstance(value, int):
            kept[name] = value
        elif isinstance(value, str):
            kept[name] = value[:80]
    return kept


# What traces can be filtered by in MLflow. Every copy of the gateway uses the same names.
TAGS = ("app", "app_channel", "feature", "logical_model", "model", "outcome", "app_version", "build", "cap",
        "source", "verdict", "os_version", "provider", "route", "prompt_cache",
        "input_kind", "output_format")  # fmt: skip


def tags(record: dict[str, Any]) -> dict[str, str]:
    """From a record that went through only_listed. MLflow takes text only."""
    deployment = os.environ.get("GATEWAY_DEPLOYMENT", "azure")
    return {
        **{name: str(record[name]) for name in TAGS if name in record},
        "gateway_host": deployment if deployment in ("local", "azure") else "other",
        "environment": os.environ.get("TRACE_ENVIRONMENT", "dev"),
        "edition": os.environ.get("TRACE_EDITION", "personal"),
    }


# OpenTelemetry GenAI registry. Use the actual provider model, without
# the gateway's routing prefix. A cache read only reuses part of a prompt.
PROVIDERS = {"anthropic": "anthropic", "openai": "openai",
             "foundry": "azure.ai.openai", "google": "gcp.vertex_ai"}


def model_attributes(record: dict[str, Any]) -> dict[str, Any]:
    provider = record.get("provider", "unknown")
    attrs: dict[str, Any] = {
        "mlflow.llm.provider": provider,
        "mlflow.llm.model": record.get("model") or "unknown",
    }
    if provider in PROVIDERS:
        attrs.update({
            "gen_ai.operation.name": "generate_content" if provider == "google" else "chat",
            "gen_ai.provider.name": PROVIDERS[provider],
            "gen_ai.request.stream": True,
        })
        if "requested_model" in record:
            attrs["gen_ai.request.model"] = record["requested_model"]
        if "first_chunk_us" in record:
            attrs["gen_ai.response.time_to_first_chunk"] = record["first_chunk_us"] / 1_000_000
    counts = {}
    for field, mlflow_name, otel_name in (
        ("input_tokens", "input_tokens", "input_tokens"),
        ("output_tokens", "output_tokens", "output_tokens"),
        ("cache_read_tokens", "cache_read_input_tokens", "cache_read.input_tokens"),
        ("cache_write_tokens", "cache_creation_input_tokens", "cache_write.input_tokens"),
    ):
        if field in record:
            counts[mlflow_name] = record[field]
            if provider in PROVIDERS:
                attrs[f"gen_ai.usage.{otel_name}"] = record[field]
    if "input_tokens" in counts and "output_tokens" in counts:
        # Cached input is already included in the prompt count.
        counts["total_tokens"] = counts["input_tokens"] + counts["output_tokens"]
        attrs["mlflow.chat.tokenUsage"] = counts
    return attrs


class Traces(Protocol):
    async def write(
        self, experiment: str, record: dict[str, Any], start_ns: int, end_ns: int
    ) -> None: ...


class MlflowTraces:
    def __init__(self, tokens: Tokens) -> None:
        self._tokens = tokens
        self._local = os.environ.get("GATEWAY_TRACE_STORE", "databricks")
        # A thread of its own, for two reasons. MLflow has one "current
        # experiment" per process, so traces go one at a time. And when Databricks
        # hangs, the shared threads must stay free: looking up addresses needs them.
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="traces")
        self._experiment: str | None = None

    async def write(
        self, experiment: str, record: dict[str, Any], start_ns: int, end_ns: int
    ) -> None:
        if self._local == "postgresql":
            # libpq gets the private socket and credentials from the host.
            # No Azure token or Databricks client belongs on this path.
            await asyncio.get_running_loop().run_in_executor(
                self._thread, self._write, "", "", experiment, only_listed(record), start_ns, end_ns,
            )
            return
        if self._local != "databricks":
            raise ValueError("unknown trace backend")
        host = providers.DatabricksConfig.from_env(
            {**os.environ, "DATABRICKS_EXPERIMENT_ID": experiment}
        ).host
        token, _ = await self._tokens.azure(providers.DATABRICKS_RESOURCE)
        await asyncio.get_running_loop().run_in_executor(
            self._thread,
            self._write, host, token, experiment, only_listed(record), start_ns, end_ns,
        )

    def _write(
        self,
        host: str,
        token: str,
        experiment: str,
        record: dict[str, Any],
        start_ns: int,
        end_ns: int,
    ) -> None:
        # MLflow reads these before every request it makes, so a renewed
        # token is picked up. It has no other way to be handed one.
        if self._local == "databricks":
            os.environ["DATABRICKS_HOST"] = host
            os.environ["DATABRICKS_TOKEN"] = token
        # Without these it can keep trying for many minutes. The Databricks SDK
        # has a time limit of its own that cannot be set, so it is not used.
        os.environ.setdefault("MLFLOW_ENABLE_DB_SDK", "false")
        os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "15")
        os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "1")
        import mlflow

        if self._experiment != experiment:
            mlflow.set_tracking_uri("databricks" if self._local == "databricks" else "postgresql:///gateway_traces")
            mlflow.set_experiment(experiment_id=experiment)
            self._experiment = experiment
        device = record.get("source") == "on_device"
        status = "OK" if record.get("outcome") == "ok" else "ERROR"
        # One row in the spending view per root. Put native token usage on
        # exactly one span or MLflow will add the same tokens twice.
        root = mlflow.start_span_no_context(
            name="device.call" if device else "gateway.call",
            span_type="CHAT_MODEL" if device else "CHAIN",
            start_time_ns=start_ns,
            tags=tags(record),
            # MLflow's own field for "who". A scrambled device ID, not a person.
            metadata={"mlflow.trace.user": record.get("install", "unknown")},
            attributes={
                **{f"gw.{name}": value for name, value in record.items()},
                **(model_attributes(record) if device else {}),
            },
        )
        try:
            if not device and "provider_us" in record:
                began = min(start_ns + record["provider_offset_us"] * 1000, end_ns)
                attrs = model_attributes(record)
                if status == "ERROR":
                    attrs["error.type"] = record.get("outcome", "unknown")
                child = mlflow.start_span_no_context(
                    name=f"{attrs['gen_ai.operation.name']} {record['requested_model']}",
                    span_type="CHAT_MODEL",
                    parent_span=root,
                    start_time_ns=began,
                    attributes=attrs,
                )
                child.end(status=status, end_time_ns=min(began + record["provider_us"] * 1000, end_ns))
        finally:
            root.end(status=status, end_time_ns=end_ns)
            mlflow.flush_trace_async_logging()
