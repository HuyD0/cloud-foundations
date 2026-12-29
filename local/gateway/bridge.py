"""A bounded Unix socket relay to the existing database. No host TCP port."""

import ipaddress
import os
import socketserver
import stat
import subprocess
import tempfile
import threading

import database
from authority import private


def relay(root, peer):
    with tempfile.NamedTemporaryFile(dir=root) as kube:
        subprocess.run(
            ["k3d", "kubeconfig", "get", "foundations"],
            check=True,
            stdout=kube,
            timeout=15,
            stderr=subprocess.DEVNULL,
        )
        kube.flush()
        kubectl = ["kubectl", "--kubeconfig", kube.name, "-n", "local-course"]
        raw = subprocess.check_output(
            kubectl
            + [
                "get",
                "pod",
                "-l",
                "app=postgres",
                "-o",
                "jsonpath={.items[*].status.podIP}",
            ],
            timeout=15,
        )
        ip = ipaddress.ip_address(raw.decode())
        if ip.is_loopback or not ip.is_private or ip.is_unspecified:
            return
        subprocess.run(
            kubectl + ["exec", "-i", "deploy/postgres", "--", "nc", str(ip), "5432"],
            stdin=peer,
            stdout=peer,
            stderr=subprocess.DEVNULL,
            timeout=900,
        )


def listen(root, forward=relay):
    private(root, True)
    slots = threading.BoundedSemaphore(4)

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            if slots.acquire(blocking=False):
                try:
                    forward(root, self.request)
                finally:
                    slots.release()

    path = root / (".s.PGSQL." + database.PORT)
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Unexpected socket path")
        path.unlink()
    server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
    server.daemon_threads = True
    return server
