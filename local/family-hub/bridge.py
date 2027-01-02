"""Owner-only socket to the local database pod. No TCP listener on the Mac."""

import ipaddress
import os
from pathlib import Path
import socketserver
import stat
import subprocess
import sys
import threading

ROOT = Path.home() / "Library/Application Support/Family Hub"
# The old copy on the course's server, or the shared database. Nothing else can be chosen.
WHERE = {(): ("local-course", 56432), ("data", "56433"): ("data", 56433)}
SPACE, PORT = WHERE[tuple(sys.argv[1:])] if __name__ == "__main__" else WHERE[()]
SOCKET = ROOT / f".s.PGSQL.{PORT}"
slots = threading.BoundedSemaphore(10)


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        if not slots.acquire(blocking=False):
            return
        try:
            config = subprocess.check_output(
                ["k3d", "kubeconfig", "get", "foundations"], timeout=12
            )
            # Use the pod's address so that normal password authentication applies.
            # Do not use kubectl port-forward or bind any IP on the Mac.
            kube = ["kubectl", "--namespace=" + SPACE]
            address = subprocess.check_output(
                kube
                + [
                    "--kubeconfig=/dev/stdin",
                    "get",
                    "pod",
                    "-l",
                    "app=postgres",
                    "-o",
                    "jsonpath={.items[0].status.podIP}",
                ],
                input=config,
                timeout=12,
            ).decode()
            ip = ipaddress.ip_address(address)
            if ip.is_loopback or not ip.is_private or ip.is_unspecified:
                return
            read, write = os.pipe()
            try:
                if len(config) > 8192 or os.write(write, config) != len(config):
                    return
                os.close(write)
                write = None
                subprocess.run(
                    kube
                    + [
                        f"--kubeconfig=/dev/fd/{read}",
                        "exec",
                        "-i",
                        "deploy/postgres",
                        "--",
                        "nc",
                        str(ip),
                        "5432",
                    ],
                    pass_fds=(read,),
                    stdin=self.request,
                    stdout=self.request,
                    timeout=3900,
                )
            finally:
                os.close(read)
                if write is not None:
                    os.close(write)
        finally:
            slots.release()


if __name__ == "__main__":
    os.umask(0o077)
    if (
        ROOT.is_symlink()
        or ROOT.stat().st_uid != os.getuid()
        or ROOT.stat().st_mode & 0o077
    ):
        raise SystemExit("Private directory required.")
    if SOCKET.exists():
        info = SOCKET.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise SystemExit("Unexpected socket path.")
        SOCKET.unlink()
    with socketserver.ThreadingUnixStreamServer(str(SOCKET), Relay) as server:
        server.serve_forever()
