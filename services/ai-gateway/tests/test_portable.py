"""No cloud, developer credentials, cluster or real tunnel."""

import asyncio
import json
import logging
import re
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import jwt
import pytest
from conftest import FULL_ENV, make_jwt
from service import credits, gateway, identity, prices, providers, tokens
from service.ledger import CapReached, Ledger
from service.settings import Settings
from service.storage import MemoryStore
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "local/gateway"))
import authority
import control
import origin
import provision
import runtime
import try_provider

NOW = datetime(2030, 1, 4, tzinfo=UTC)
MODEL = "claude-haiku-5-5"
SECOND = "openai/gpt-5.4-mini"
HOST = "gateway.example.test"


def address(*headers):
    return gateway._address(Request({"type": "http", "headers": list(headers)}))


def test_only_one_valid_cloudflare_address(monkeypatch):
    fake = (b"x-forwarded-for", b"192.0.2.1, 192.0.2.2")
    real = (b"cf-connecting-ip", b"192.0.2.3")
    assert address(fake, real) == "192.0.2.2"
    monkeypatch.setenv("GATEWAY_CLIENT_ADDRESS", "cloudflare")
    assert address(fake, real) == "192.0.2.3"
    assert address((real[0], b"::ffff:192.0.2.3")) == "192.0.2.3"
    for bad in (
        (fake,),
        (real, real),
        ((real[0], fake[1]),),
        ((real[0], b"::1%eth0"),),
    ):
        with pytest.raises(gateway.Problem):
            address(*bad)


@pytest.mark.anyio
async def test_public_allowlist(tmp_path):
    async def ok(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    config = origin.config(tmp_path, HOST, str(uuid.uuid4()))
    assert config["ingress"][-1] == {"service": "http_status:404"}
    assert config["ingress"][0]["service"].startswith("unix:")
    match = re.compile(config["ingress"][0]["path"])
    transport = httpx.ASGITransport(app=origin.public(ok, HOST))
    async with httpx.AsyncClient(
        transport=transport, base_url="https://" + HOST
    ) as client:
        for path, method in origin.ROUTES.items():
            assert (
                match.fullmatch(path)
                and (await client.request(method, path)).status_code == 204
            )
        for path in (
            "/",
            "/probe/identity",
            "/identity",
            "/metrics",
            "/status/",
            "/%73tatus",
            "/docs",
        ):
            assert (
                not match.fullmatch(path)
                and (await client.get(path)).status_code == 404
            )
        assert (await client.post("/status")).status_code == 404
        assert (
            await client.get("/status", headers={"host": "other.test"})
        ).status_code == 404
        assert (await client.get("/status?bad=1")).status_code == 404


@pytest.mark.anyio
async def test_identity_header_and_resource(tmp_path):
    lab, storage = "api://test", tokens.STORAGE_RESOURCE
    allowed = {lab, storage}
    assert authority.scope(storage, allowed) == "https://storage.azure.com//.default"
    assert authority.scope(lab, allowed) == lab + "/.default"
    assert providers.DATABRICKS_RESOURCE not in runtime.allowed(FULL_ENV)
    assert FULL_ENV["GOOGLE_WIF_AUDIENCE"] in runtime.allowed(FULL_ENV)
    with pytest.raises(ValueError):
        authority.scope("api://wrong", allowed)
    client = str(uuid.uuid4())
    sentinel = make_jwt()
    with authority.endpoint(client, allowed, lambda r: sentinel) as env:
        assert env["IDENTITY_ENDPOINT"].startswith("http://127.0.0.1:")
        async with httpx.AsyncClient(trust_env=False) as http:
            assert await identity.fetch_identity_token(http, storage, env) == sentinel
            for changes in ({"IDENTITY_HEADER": "wrong"}, {"AZURE_CLIENT_ID": "other"}):
                with pytest.raises(identity.IdentityError):
                    await identity.fetch_identity_token(http, storage, env | changes)
            with pytest.raises(identity.IdentityError):
                await identity.fetch_identity_token(http, "api://wrong", env)
    with authority.endpoint(client, allowed, lambda r: sentinel) as again:
        assert env["IDENTITY_HEADER"] != again["IDENTITY_HEADER"]


def test_overlap_and_signature(tmp_path, monkeypatch):
    (tmp_path / "certificates").mkdir(mode=0o700)
    authority.save(tmp_path / "identity.tfvars.json", b'{"name":"example"}')
    authority.save(tmp_path / "profile.json", b"{}")
    client, tenant = str(uuid.uuid4()), str(uuid.uuid4())

    def bind():
        state = json.loads((tmp_path / "identity.tfvars.json").read_bytes())
        assert all(set(v) == {"pem", "expires"} for v in state["certificates"].values())
        values = {
            "client_id": client,
            "object_id": str(uuid.uuid4()),
            "certificate_names": list(state["certificates"]),
        }
        monkeypatch.setattr(
            provision,
            "capture",
            lambda *a: {k: {"value": v} for k, v in values.items()},
        )
        provision.bind(tmp_path, tmp_path)
        return json.loads((tmp_path / "profile.json").read_bytes())["active"]

    provision.renew(tmp_path)
    first = bind()
    provision.renew(tmp_path)
    second = bind()
    assert second != first
    for name in (first, second):
        folder = tmp_path / "certificates" / name
        cert, _ = authority.pair(folder, margin=30)
        inputs = json.loads((tmp_path / "identity.tfvars.json").read_bytes())
        expiry = inputs["certificates"][name]["expires"]
        assert expiry.endswith("Z")
        assert datetime.fromisoformat(expiry) == cert.not_valid_after_utc
        with pytest.raises(ValueError):
            authority.pair(folder, margin=181)

        def post(url, data):
            claims = jwt.decode(
                data["client_assertion"],
                cert.public_key(),
                algorithms=["PS256"],
                audience=url,
            )
            assert (
                claims["iss"] == claims["sub"] == client
                and claims["exp"] - claims["iat"] <= 300
            )
            return httpx.Response(200, json={"access_token": "synthetic"})

        assert (
            authority.exchange(tenant, client, "api://lab", {"api://lab"}, folder, post)
            == "synthetic"
        )
    provision.revert_certificate(tmp_path)
    assert json.loads((tmp_path / "profile.json").read_bytes())["active"] == first
    (folder / "private.pem").chmod(0o644)
    with pytest.raises(ValueError):
        authority.pair(folder)


@pytest.mark.anyio
async def test_single_use_exchange(monkeypatch):
    for k, v in FULL_ENV.items():
        monkeypatch.setenv(k, v)
    seen = set()

    async def fresh(*args):
        return make_jwt(jti=str(uuid.uuid4()))

    async def swap(client, config, token):
        assert token not in seen
        seen.add(token)
        return SimpleNamespace(access_token="synthetic", expires_in=300)

    monkeypatch.setattr(identity, "fetch_identity_token", fresh)
    monkeypatch.setattr(providers, "exchange_anthropic", swap)
    held = tokens.Tokens(None, now=lambda: 1800000000)
    await asyncio.gather(held.anthropic(), held.anthropic())
    assert len(seen) == 1
    held.forget("anthropic")
    await held.anthropic()
    assert len(seen) == 2


def policy(cash=False):
    entry = dict(
        checked=NOW.isoformat(),
        expires=(NOW + timedelta(days=2)).isoformat(),
        remaining_micros=100000,
        enabled_models=[MODEL, SECOND],
    )
    return json.dumps(
        {
            "balances": {"anthropic": entry, "openai": entry},
            "routes": {"ask": {"order": [SECOND, MODEL], "allow_standard": cash}},
        }
    )


@pytest.mark.anyio
async def test_credit_order_atomic_debit_and_expiry(monkeypatch):
    for key, value in FULL_ENV.items():
        monkeypatch.setenv(key, value)
    settings = Settings.from_env(
        dict(
            ANTHROPIC_MODEL=MODEL,
            SPEND_STORAGE_ACCOUNT="example",
            SPEND_TABLE="spend",
            GATEWAY_APPS=json.dumps(
                {"play": {"models": ["ask"], "app_id": "ABCDE12345.com.example.play"}}
            ),
        )
    )
    routes = credits.read(policy(), settings.models)
    first = routes["ask"][0][0]
    assert first.current(NOW) and not first.current(NOW + timedelta(hours=24))
    ledger = Ledger(MemoryStore(), settings, lambda: NOW)
    caller = SimpleNamespace(app=settings.apps["play"], install="sample")
    results = await asyncio.gather(
        *(
            ledger.reserve(
                str(i), caller.app, caller.install, "openai", 60000, offer=first
            )
            for i in range(2)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(r, CapReached) for r in results) == 1
    stub = SimpleNamespace(
        routes=routes,
        paused_until={},
        settings=settings,
        clock=lambda: NOW,
        ledger=ledger,
        _ready=lambda c, m: (b"", 80000 if m == SECOND else 1),
    )
    request = SimpleNamespace(logical="ask", max_tokens=100)
    record = {}
    stub._ready = lambda c, m: (b"", 1)
    initial = await gateway.Gateway._reserve_route(stub, request, caller, record)
    assert initial[0] == SECOND
    await ledger.settle(initial[-1], 0)
    with monkeypatch.context() as absent:
        absent.delenv("OPENAI_SERVICE_ACCOUNT_ID")
        assert (await gateway.Gateway._reserve_route(stub, request, caller, record))[
            0
        ] == MODEL
    stub._ready = lambda c, m: (b"", 80000 if m == SECOND else 1)
    assert prices.worst_case(SECOND, 80000, 100) > first.ceiling - 60000
    chosen = await gateway.Gateway._reserve_route(stub, request, caller, record)
    assert chosen[0] == MODEL and record["route"] == "credit_estimate"
    revised = json.loads(policy())
    later = revised["balances"]["openai"]
    later.update(remaining_micros=50000, included_spend_micros=60000)
    stub.routes = credits.read(json.dumps(revised), settings.models)
    stub._ready = lambda c, m: (b"", 1)
    # Earlier spending already reflected in the statement should count only once.
    renewed = await gateway.Gateway._reserve_route(stub, request, caller, record)
    assert renewed[0] == SECOND
    await ledger.settle(renewed[-1], 0)
    later.update(included_spend_micros=61000)
    stub.routes = credits.read(json.dumps(revised), settings.models)
    assert (await gateway.Gateway._reserve_route(stub, request, caller, record))[
        0
    ] == MODEL
    stub.clock = lambda: NOW + timedelta(days=1)
    with pytest.raises(CapReached):
        await gateway.Gateway._reserve_route(stub, request, caller, {})
    stub.routes = credits.read(policy(True), settings.models)
    await gateway.Gateway._reserve_route(stub, request, caller, record)
    assert record["route"] == "standard"
    with pytest.raises(providers.ConfigError):
        credits.read(policy().replace(SECOND, "unknown"), settings.models)


def test_private_log_filter():
    def line(s):
        return logging.LogRecord("test", 20, "", 1, s, (), None)

    filt = runtime.SafeEvents()
    record = line('{"event":"call","body":"discard","token":"discard"}')
    assert filt.filter(record) and record.getMessage() == "call"
    assert not filt.filter(line("unstructured"))
    assert not filt.filter(line('{"event":"discard"}'))


def test_plan_gate_is_additive():
    import guard

    app = str(uuid.uuid4())
    original = {"attribute_condition": "assertion.sub in ['abc']", "issuer": "original"}
    change = dict(
        actions=["update"],
        before=original,
        after=dict(original, attribute_condition=f"assertion.sub in ['abc', '{app}']"),
    )
    item = dict(address=guard.PROVIDER, change=change, mode="managed")
    plan = dict(
        complete=True,
        variables={"gateway_application": {"value": {"object_id": app}}},
        resource_changes=[item],
    )
    assert guard.check(plan, "gcp") == 1
    for modification in [
        {"actions": ["delete", "create"]},
        {"actions": ["delete"]},
        {"after": dict(change["after"], issuer="other")},
        {"after": dict(original, attribute_condition=f"assertion.sub in ['{app}']")},
        {"after_unknown": {"issuer": True}},
    ]:
        with pytest.raises(ValueError):
            guard.check(
                dict(plan, resource_changes=[dict(item, change=change | modification)]),
                "gcp",
            )
    for addr in ("databricks_permissions.traces", "terraform_data.gemini_spend_cap"):
        with pytest.raises(ValueError):
            guard.check(dict(plan, resource_changes=[dict(item, address=addr)]), "gcp")


def test_tester_preview_uses_private_files_and_the_staged_settings(monkeypatch, tmp_path):
    from test_tester import EXAMPLE, ON, SETTINGS

    monkeypatch.setattr(runtime, "ROOT", tmp_path)
    apps = json.loads(SETTINGS["GATEWAY_APPS"])
    authority.save(tmp_path / "apps.json", json.dumps(apps).encode())
    apps["play"].pop("trace_experiment")
    profile = SETTINGS | ON | {"GATEWAY_APPS": json.dumps(apps)}
    authority.save(tmp_path / "profile.json", json.dumps({"env": profile}).encode())
    assert "GATEWAY_TESTER_MODELS" not in runtime.worker_settings()
    path = tmp_path / "tester-models.json"
    authority.save(path, EXAMPLE.read_bytes())
    assert runtime.worker_settings()["GATEWAY_TESTER_MODELS"] == EXAMPLE.read_text()
    assert runtime.check_tester().tester.test_models == json.loads(EXAMPLE.read_text())
    # The release's own models take over from the first ones in the profile.
    assert "GATEWAY_CHOICES" not in runtime.worker_settings()
    release = tmp_path / "release"
    release.mkdir(mode=0o700)
    monkeypatch.setattr(runtime, "RELEASE", release)
    repo = Path(runtime.__file__).parents[2]
    reviewed = provision.chosen((repo / control.MODELS).read_text())
    authority.save(release / "models.json", json.dumps(reviewed).encode())
    chosen = runtime.check_tester()
    assert chosen.default_model in chosen.choices and len(chosen.choices) > 1
    alpha = tmp_path / "alpha-apps.json"
    assert not runtime.check_tester().alpha_ids
    ids = {"play": apps["play"]["app_id"] + ".dev"}
    authority.save(alpha, json.dumps(ids).encode())
    assert runtime.check_tester().alpha_ids == ids
    alpha.chmod(0o644)
    with pytest.raises(ValueError):
        runtime.worker_settings()
    alpha.unlink()
    alpha.symlink_to(EXAMPLE)
    with pytest.raises(ValueError):
        runtime.worker_settings()
    alpha.unlink()
    path.chmod(0o644)
    with pytest.raises(ValueError):
        runtime.worker_settings()
    path.unlink()
    path.symlink_to(EXAMPLE)
    with pytest.raises(ValueError):
        runtime.worker_settings()
    path.unlink()
    authority.save(path, EXAMPLE.read_bytes())
    apps["play"]["models"].append("test-openai")
    profile["GATEWAY_APPS"] = json.dumps(apps)
    authority.save(tmp_path / "profile.json", json.dumps({"env": profile}).encode(), replace=True)
    with pytest.raises(ValueError, match="app settings"):
        runtime.check_tester()


def test_installed_check_needs_one_choice_before_any_sign_in(monkeypatch, tmp_path, capsys):
    from test_tester import CHECKS, SETTINGS

    settings = Settings.from_env(SETTINGS | CHECKS)
    monkeypatch.setattr(try_provider, "sign_in", lambda *_: pytest.fail("no sign-in expected"))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(ValueError):
        try_provider.confirm(settings, HOST, tmp_path)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    for answer in ("", "all", "test-openai test-gemini"):
        monkeypatch.setattr("builtins.input", lambda _: answer)
        try_provider.confirm(settings, HOST, tmp_path)
        text = capsys.readouterr().out
        assert text.count("gateway reservation US$") == 2 and "Cancelled" in text
    with pytest.raises(ValueError):
        try_provider.confirm(settings, "other.example.test", tmp_path)


@pytest.mark.parametrize("status", [200, 307, 429, 502])
def test_installed_check_sends_once_without_disclosing_content(monkeypatch, tmp_path, capsys, status):
    from test_gateway import MARKER, WHOLE
    from test_tester import CHECKS, SETTINGS

    settings = Settings.from_env(SETTINGS | CHECKS)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda _: "test-openai")
    seen = []

    def cli(args, **kw):
        assert args[:3] == ["az", "account", "get-access-token"]
        assert args[args.index("--scope") + 1] == f"api://{settings.tester.audience}/.default"
        assert kw["capture_output"] and kw["check"] and kw["env"]["HOME"] == str(tmp_path)
        return SimpleNamespace(stdout=b"FAKE-TEST-VALUE\n")

    def send(request):
        seen.append(request)
        assert request.method == "POST" and request.url.host == HOST
        assert request.headers["authorization"] == "Bearer FAKE-TEST-VALUE"
        assert request.headers["X-Gateway-Test-Model"] == settings.tester.test_models["test-openai"]
        body = json.loads(request.content)
        assert body["model"] == "test-openai" and body["max_tokens"] == 64
        return httpx.Response(status, content=WHOLE,
                              headers={"Content-Type": "text/event-stream", "Location": "https://other.test"})

    client = httpx.Client
    monkeypatch.setattr(try_provider, "subprocess", SimpleNamespace(run=cli))
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(send), **kw))
    if status == 200:
        try_provider.confirm(settings, HOST, tmp_path)
    else:
        with pytest.raises(ValueError):
            try_provider.confirm(settings, HOST, tmp_path)
    text = capsys.readouterr().out
    assert len(seen) == 1 and (status == 200) == ("stream complete" in text)
    assert MARKER not in text and "FAKE-TEST-VALUE" not in text and "Ready" not in text


def test_models_that_cannot_start_stop_an_install_before_disconnecting(monkeypatch, tmp_path):
    from test_tester import CHECKS, SETTINGS

    target = tmp_path / "release"
    target.mkdir(mode=0o700)
    for module in (control, runtime):
        monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(runtime, "RELEASE", target)
    # As on the Mac, which has no settings for Foundry, and keeps trace experiments out of the
    # profile: only apps.json has them.
    plain = {name: value for name, value in SETTINGS.items() if name != "FOUNDRY_ENDPOINT"}
    apps = json.loads(plain["GATEWAY_APPS"])
    for app in apps.values():
        app.pop("trace_experiment", None)
    plain["GATEWAY_APPS"] = json.dumps(apps)
    authority.save(tmp_path / "profile.json", json.dumps({"env": plain}).encode())
    good = {"default": "claude-haiku-5-5", "choices": ["claude-haiku-5-5"], "by_feature": {}}
    authority.save(tmp_path / "apps.json", SETTINGS["GATEWAY_APPS"].encode())
    authority.save(target / "models.json", json.dumps(good).encode())
    runtime.check_settings()
    # Also before the first install, and whatever an old apps.json says.
    (tmp_path / "apps.json").unlink()
    runtime.check_settings()
    # And with provider checks set up. check-tester reads that file.
    authority.save(tmp_path / "tester-models.json", CHECKS["GATEWAY_TESTER_MODELS"].encode())
    runtime.check_settings()
    (tmp_path / "tester-models.json").unlink()
    bad = good | {"choices": ["claude-haiku-5-5", "foundry/gpt-5.4-mini"]}
    authority.save(target / "models.json", json.dumps(bad).encode(), replace=True)
    monkeypatch.setattr(control, "stop", lambda job: pytest.fail("stopped a running service"))

    def run(*args, **options):
        assert args[-1] == "check-settings"
        runtime.check_settings()

    monkeypatch.setattr(control, "run", run)
    monkeypatch.setattr(control, "release", lambda which="current": target)
    with pytest.raises(Exception, match="FOUNDRY_ENDPOINT"):
        control.activate("staged")


def test_invalid_tester_file_stops_install_before_disconnecting(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    authority.save(tmp_path / "tester-models.json", b"{}")
    monkeypatch.setattr(control, "stop", lambda job: pytest.fail("stopped a running service"))

    def invalid(*args, **options):
        assert args[-1] == "check-tester"
        raise ValueError("invalid settings")

    monkeypatch.setattr(control, "run", invalid)
    monkeypatch.setattr(control, "release", lambda which="current": tmp_path)
    with pytest.raises(ValueError, match="invalid settings"):
        control.activate("staged")


def test_release_selection_and_safe_dns(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control, "AGENTS", tmp_path)
    one, two = "a" * 40, "b" * 40
    host = {"host": HOST}
    authority.save(tmp_path / "profile.json", json.dumps(host).encode())
    for key, value in (("current", one), ("staged", two)):
        (tmp_path / "releases" / value).mkdir(mode=0o700, parents=True)
        authority.save(tmp_path / key, value.encode())
    started = []
    monkeypatch.setattr(control, "stop", lambda job: None)
    monkeypatch.setattr(control, "start", lambda job, args: started.append(job))
    monkeypatch.setattr(control, "ready", lambda folder: None)
    monkeypatch.setattr(control, "run", lambda *a, **kw: b"")
    control.activate("staged")
    assert control.release().name == two
    control.activate("previous")
    assert control.release().name == one
    assert started == ["bridge", "serve"] * 2
    tunnel = str(uuid.uuid4())
    authority.save(tmp_path / "tunnel-id", tunnel.encode())
    authority.save(tmp_path / "tunnel.json", json.dumps({"TunnelID": tunnel}).encode())
    authority.save(
        tmp_path / "ingress.json",
        json.dumps(origin.config(tmp_path, HOST, tunnel)).encode(),
    )
    monkeypatch.setattr(control, "loaded", lambda name: (True, True))
    commands = []

    def occupied(*args, **kw):
        commands.append(args)
        return b"status: NOERROR, ANSWER: 1,"

    monkeypatch.setattr(control, "run", occupied)
    with pytest.raises(ValueError):
        control.connector("dns")
    assert [x[0] for x in commands] == ["dig"]


@pytest.mark.anyio
async def test_two_grants_independent_expiry_and_one_counter():
    payload = json.loads(policy())
    first = dict(
        kind="promotion",
        remaining_micros=40000,
        expires=(NOW + timedelta(hours=1)).isoformat(),
        approved=True,
    )
    later = dict(
        kind="purchased",
        remaining_micros=60000,
        expires=(NOW + timedelta(days=3)).isoformat(),
        approved=False,
    )
    balance = payload["balances"]["openai"]
    del balance["expires"]
    balance["grants"] = [later, first]
    models = {"ask": MODEL}

    def offers():
        return credits.read(json.dumps(payload), models)["ask"][0]

    assert [v.model for v in offers()] == [SECOND, MODEL]
    assert not offers()[0].covers(NOW, 40000, 1)
    assert not offers()[0].current(NOW + timedelta(hours=1))
    later["approved"] = True
    a, middle, b = offers()
    assert [a.model, middle.model, b.model] == [SECOND, MODEL, SECOND]
    assert not a.covers(NOW, 30000, 10001)
    assert b.covers(NOW, 30000, 70000)
    assert not b.covers(NOW, 30000, 70001)
    assert not b.covers(NOW + timedelta(hours=2), 0, 60001)
    assert not b.covers(NOW + timedelta(hours=24), 0, 1)
    settings = SimpleNamespace(
        install_day_cap=200000, install_month_cap=200000, provider_month_cap=200000
    )
    ledger = Ledger(MemoryStore(), settings, lambda: NOW)
    app = SimpleNamespace(name="example", day_cap=200000)
    await ledger.reserve("one", app, "phone", "openai", 40000, offer=a)
    with pytest.raises(CapReached):
        await ledger.reserve("two", app, "phone", "openai", 60001, offer=b)
    await ledger.reserve("three", app, "phone", "openai", 60000, offer=b)
    for bad in (
        {"kind": "unverified"},
        {"approved": "yes"},
        {"remaining_micros": 60001},
        {"expires": "2030-01-01"},
    ):
        balance["grants"] = [first, later | bad]
        with pytest.raises(providers.ConfigError):
            offers()
    balance.update(grants=[first, first], remaining_micros=80000)
    with pytest.raises(providers.ConfigError):
        offers()
