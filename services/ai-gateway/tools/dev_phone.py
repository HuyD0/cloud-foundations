#!/usr/bin/env python3
"""make dev-phone: the dev gateway, reachable by your own iPhone.

1. Starts Tailscale if it is off, and says what that also puts back on the
   public internet, if you once shared something there.
2. Shares the gateway on your tailnet, over https on a port of its own.
3. Runs the gateway (dev/app.py) and lets only your own Tailscale login sign in.

Ctrl-C ends the gateway and the sharing, and stops Tailscale again if this
script started it. The sharing runs in Tailscale's foreground mode, so Tailscale
itself drops it when this ends. Other things you share are not touched.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent.parent
MAC_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Stop(Exception):
    """Something the owner has to put right. The message says what."""


def tailscale() -> str:
    found = shutil.which("tailscale") or (MAC_APP if Path(MAC_APP).exists() else None)
    if found is None:
        raise Stop("Tailscale is not installed: https://tailscale.com/download")
    return found


def read(command: list[str]) -> dict[str, Any]:
    done = subprocess.run(command, capture_output=True, text=True, timeout=20)
    try:
        value = json.loads(done.stdout or "{}")
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise Stop("Tailscale gave no readable answer. Is its app open?")
    return value


def is_off(cli: str) -> bool:
    state = read([cli, "status", "--json"]).get("BackendState")
    if state == "NeedsLogin":
        raise Stop("Tailscale is signed out. Sign in with its app, then run this again.")
    return state != "Running"


def start(cli: str) -> None:
    print("Tailscale is off. Starting it.")
    try:
        # No flags: with none, "up" keeps every setting as it is.
        subprocess.run([cli, "up"], check=True, timeout=60)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise Stop("Tailscale did not start. Open its app and try there.") from None
    for _ in range(30):
        if not is_off(cli):
            return
        time.sleep(1)
    raise Stop("Tailscale did not finish starting.")


def switch_off(cli: str) -> None:
    try:
        subprocess.run([cli, "down"], check=True, timeout=20)
        print("Tailscale is off again.")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        print("Tailscale may still be on: check its app.", file=sys.stderr)


def me(status: dict[str, Any]) -> tuple[str, str]:
    """This Mac's name on the tailnet, and the login it belongs to."""
    this = status.get("Self") or {}
    name = str(this.get("DNSName") or "").rstrip(".")
    user = (status.get("User") or {}).get(str(this.get("UserID"))) or {}
    login = str(user.get("LoginName") or "")
    if not name or not status.get("CertDomains"):
        raise Stop("Switch on MagicDNS and HTTPS certificates in Tailscale's admin console, under DNS.")
    if "@" not in login or login == "tagged-devices":
        raise Stop("This Mac has no Tailscale login of its own, so your phone cannot be told from others.")
    return name, login


def shared(config: dict[str, Any]) -> tuple[set[int], list[str]]:
    """The ports already in use, and the addresses open to the internet."""
    parts = [config, *(config.get("Foreground") or {}).values()]
    ports = {int(port) for part in parts for port in part.get("TCP") or {}}
    public = [name for part in parts for name, on in (part.get("AllowFunnel") or {}).items() if on]
    return ports, sorted(public)


def group_alive(process: subprocess.Popen[bytes]) -> bool:
    process.poll()  # lets go of the first one once it has ended
    try:
        os.killpg(process.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def end(process: subprocess.Popen[bytes] | None) -> None:
    """Ends it and whatever it started: on a Mac the tailscale command is a small
    script around the real one, and only the real one ends the sharing."""
    if process is None:
        return
    for sign, seconds in ((signal.SIGINT, 10), (signal.SIGKILL, 2)):
        try:
            os.killpg(process.pid, sign)  # its own group: start_new_session
        except (ProcessLookupError, PermissionError):  # nothing left in it
            break
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and group_alive(process):
            time.sleep(0.1)
    process.wait()


def run(port: int, https_port: int) -> int:
    cli = tailscale()
    started = False
    sharing: subprocess.Popen[bytes] | None = None
    serving: subprocess.Popen[bytes] | None = None
    try:
        # Tailscale answers this while it is off, too.
        ports, public = shared(read([cli, "serve", "status", "--json"]))
        if https_port in ports:
            raise Stop(f"Port {https_port} is already shared by Tailscale. Use another: HTTPS_PORT=8445")
        if is_off(cli):
            started = True  # before "up", so that a start cut short is undone too
            start(cli)
        name, login = me(read([cli, "status", "--json"]))
        if public:
            print("Note: with Tailscale on, these are open to the whole internet (tailscale funnel status):")
            print("".join(f"  https://{address}\n" for address in public), end="")

        env = {**os.environ, "DEV_PHONE_LOGIN": login}
        serving = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "dev.app:build", "--factory",
             "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
            cwd=HERE, env=env, start_new_session=True,
        )  # fmt: skip
        sharing = subprocess.Popen(
            [cli, "serve", f"--https={https_port}", f"http://127.0.0.1:{port}"],
            stdout=subprocess.DEVNULL, start_new_session=True,
        )  # fmt: skip
        print(f"\nThe address for the app (BOTLANE_DEV_GATEWAY_HOST in Local.xcconfig):\n  {name}:{https_port}")
        print("The phone needs Tailscale switched on. Ctrl-C ends this.\n", flush=True)
        while serving.poll() is None and sharing.poll() is None:
            time.sleep(0.5)
        raise Stop("The gateway ended." if serving.poll() is not None else "Tailscale stopped sharing.")
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        for sign in SIGNALS:  # a second Ctrl-C must not cut this short
            signal.signal(sign, signal.SIG_IGN)
        end(sharing)
        end(serving)
        if started:
            switch_off(cli)


def main() -> int:
    ask = argparse.ArgumentParser(description="The dev gateway for your own iPhone.")
    ask.add_argument("--port", type=int, default=8080)
    ask.add_argument("--https-port", type=int, default=int(os.environ.get("HTTPS_PORT") or 8444))
    given = ask.parse_args()

    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    for sign in SIGNALS:
        signal.signal(sign, stop)
    try:
        return run(given.port, given.https_port)
    except Stop as why:
        print(why, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
