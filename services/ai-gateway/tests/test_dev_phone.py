"""tools/dev_phone.py, against a make-believe Tailscale. Nothing real is started."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "dev_phone.py"
spec = importlib.util.spec_from_file_location("dev_phone", SCRIPT)
assert spec and spec.loader
dev_phone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev_phone)


class Tailscale:
    def __init__(self, monkeypatch, state="Running", serve=None) -> None:
        self.state, self.serve = state, serve or {}
        self.ran: list[list[str]] = []
        self.opened: list[tuple[list[str], dict]] = []
        self.login = "me@example.com"
        self.ends = KeyboardInterrupt
        monkeypatch.setattr(dev_phone, "tailscale", lambda: "ts")
        monkeypatch.setattr(dev_phone, "read", self.read)
        monkeypatch.setattr(dev_phone.subprocess, "run", self.run)
        monkeypatch.setattr(dev_phone.subprocess, "Popen", self.popen)
        monkeypatch.setattr(dev_phone.time, "sleep", self.sleep)
        self.ended: list[object] = []
        monkeypatch.setattr(dev_phone, "end", self.ended.append)
        self.ignored: list[object] = []
        monkeypatch.setattr(dev_phone.signal, "signal", lambda sign, _: self.ignored.append(sign))

    def read(self, command):
        if command[1] == "serve":
            return self.serve
        return {
            "BackendState": self.state,
            "CertDomains": ["mac.example.ts.net"],
            "Self": {"DNSName": "mac.example.ts.net.", "UserID": 7},
            "User": {"7": {"LoginName": self.login}},
        }

    def run(self, command, **_):
        self.ran.append(command[1:])
        self.state = {"up": "Running", "down": "Stopped"}[command[1]]

    def popen(self, command, **options):
        self.opened.append((command, options))
        return SimpleNamespace(poll=lambda: None)

    def sleep(self, _):
        raise self.ends


def test_starts_tailscale_when_off_and_stops_it_again(monkeypatch, capsys):
    ts = Tailscale(monkeypatch, state="Stopped")
    assert dev_phone.run(8080, 8444) == 0
    assert ts.ran == [["up"], ["down"]]
    assert len(ts.ended) == 2  # the sharing and the gateway
    assert ts.ignored == list(dev_phone.SIGNALS)  # a second Ctrl-C cannot cut the end short
    assert "mac.example.ts.net:8444" in capsys.readouterr().out


def test_leaves_tailscale_on_when_it_was_on(monkeypatch):
    ts = Tailscale(monkeypatch)
    dev_phone.run(8080, 8444)
    assert ts.ran == []


def test_shares_one_port_and_lets_only_the_owner_in(monkeypatch):
    ts = Tailscale(monkeypatch)
    dev_phone.run(8080, 8444)
    (gateway, options), (sharing, _) = ts.opened
    assert options["env"]["DEV_PHONE_LOGIN"] == "me@example.com"
    assert gateway[gateway.index("--host") + 1] == "127.0.0.1"
    assert sharing == ["ts", "serve", "--https=8444", "http://127.0.0.1:8080"]  # no --bg, no funnel


def test_a_port_that_is_shared_already_is_left_alone(monkeypatch):
    for serve in ({"TCP": {"8444": {}}}, {"Foreground": {"x": {"TCP": {"8444": {}}}}}):
        ts = Tailscale(monkeypatch, state="Stopped", serve=serve)
        with pytest.raises(dev_phone.Stop, match="8444"):
            dev_phone.run(8080, 8444)
        assert ts.opened == [] and ts.ran == []


def test_says_what_is_open_to_the_internet(monkeypatch, capsys):
    Tailscale(monkeypatch, serve={"TCP": {"443": {}}, "AllowFunnel": {"mac.example.ts.net:443": True}})
    dev_phone.run(8080, 8444)
    assert "https://mac.example.ts.net:443" in capsys.readouterr().out


def test_signed_out_or_tagged_is_the_owners_to_fix(monkeypatch):
    ts = Tailscale(monkeypatch, state="NeedsLogin")
    with pytest.raises(dev_phone.Stop, match="Sign in"):
        dev_phone.run(8080, 8444)
    ts = Tailscale(monkeypatch)
    ts.login = "tagged-devices"
    with pytest.raises(dev_phone.Stop, match="login"):
        dev_phone.run(8080, 8444)
    assert ts.opened == []


def test_ending_reaches_the_program_behind_a_wrapper(tmp_path):
    """The Mac's tailscale command is a shell script that runs the real one."""
    inner = tmp_path / "pid"
    wrapper = f"sh -c 'echo $$ > {inner}; exec sleep 60'; true"
    process = subprocess.Popen(["sh", "-c", wrapper], start_new_session=True)
    for _ in range(100):
        if inner.exists() and inner.read_text().strip():
            break
        time.sleep(0.05)
    dev_phone.end(process)
    with pytest.raises(ProcessLookupError):
        os.kill(int(inner.read_text()), 0)


def test_a_start_that_is_cut_short_is_undone(monkeypatch):
    ts = Tailscale(monkeypatch, state="Stopped")
    really = ts.run

    def slow(command, **options):
        really(command, **options)
        if command[1] == "up":
            ts.state = "Starting"

    monkeypatch.setattr(dev_phone.subprocess, "run", slow)
    assert dev_phone.run(8080, 8444) == 0  # Ctrl-C while waiting for it
    assert ts.ran == [["up"], ["down"]] and ts.opened == []


def test_says_so_when_tailscale_did_not_go_off(monkeypatch, capsys):
    ts = Tailscale(monkeypatch, state="Stopped")
    really = ts.run

    def stuck(command, **options):
        really(command, **options)
        if command[1] == "down":
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(dev_phone.subprocess, "run", stuck)
    dev_phone.run(8080, 8444)
    said = capsys.readouterr()
    assert "may still be on" in said.err and "off again" not in said.out
