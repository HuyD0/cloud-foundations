"""Generate the read-only candidate acceptance query for the local reporting view."""

import re


def statement(request, name, model, maximum):
    if not (isinstance(request, str) and re.fullmatch(r"gw_[0-9a-f]{32}", request)
            and name in ("test-gemini", "test-openai")
            and re.fullmatch(r"(google|openai)/[a-zA-Z0-9._-]+", model)
            and type(maximum) is int and 0 < maximum < 10_000):
        raise ValueError("Unexpected test response or model.")
    provider = model.split("/")[0]
    # Gate on this exact stream, never the newest row for a model.
    return f"""select case when count(*) = 1 and count(*) filter (
      where app='tester' and feature='test' and outcome='ok' and source='gateway'
      and provider='{provider}' and model='{model}' and cost_basis='real'
      and usd between 0 and {maximum}/1000000.0 and input_tokens>0 and output_tokens>0
      and exists (select 1 from local_spans where name='gateway.call'
        and attributes['gw.request_id']::varchar='{request}'
        and attributes['gw.logical_model']::varchar='{name}'
        and attributes['gw.first_text_ms']::bigint between 0 and attributes['gw.total_ms']::bigint
        and attributes['gw.stop_reason']::varchar='end_turn')
      )=1 then 'delivery_verified' else 'missing' end as result
      from calls where origin='local' and request_id='{request}'"""
