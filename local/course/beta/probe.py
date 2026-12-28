"""Test the connector's allowed network path without mounting credentials or using public DNS."""

from pathlib import Path
import re
import runpy
import time

origin = runpy.run_path(str(Path(__file__).with_name("origin.py")))
run, require, ns = origin["run"], origin["require"], origin["TUNNEL"]

# Only public trust material and the route are mounted. No credential or service account.
CHECK = """
import concurrent.futures, http.client, json, socket, ssl, time, urllib.parse
from pathlib import Path
time.sleep(5)
config = json.loads(Path('/etc/cloudflared/config.yaml').read_text())
rule, fallback = config['ingress']
origin = urllib.parse.urlsplit(rule['service'])
host = rule['hostname']
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
context.load_verify_locations(cafile=rule['originRequest']['caPool'])
with socket.create_connection((origin.hostname, origin.port), timeout=6) as conn:
    with context.wrap_socket(conn, server_hostname=rule['originRequest']['originServerName']) as tls:
        tls.sendall(('GET / HTTP/1.1\\r\\nHost: ' + host + '\\r\\nX-Forwarded-Email: forged@example.invalid\\r\\nConnection: close\\r\\n\\r\\n').encode())
        res = http.client.HTTPResponse(tls)
        res.begin()
        dest = urllib.parse.urlsplit(res.headers.get('Location', ''))
        assert res.status == 302 and dest.scheme == 'https' and dest.hostname.endswith('.ciamlogin.com')
        assert urllib.parse.parse_qs(dest.query)['redirect_uri'] == ['https://' + host + '/oauth2/callback']
def blocked(endpoint):
    address, port = endpoint
    ip = socket.gethostbyname(address + '.svc.cluster.local')
    try:
        with socket.create_connection((ip, port), timeout=3):
            return False
    except OSError:
        return True
checks = [('course.' + ns, 8787) for ns in ('local-course', 'local-course-beta')]
checks += [('postgres.' + ns, 5432) for ns in ('local-course', 'local-course-beta')]
checks += [('login.local-course', 4180)]
with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
    assert all(pool.map(blocked, checks))
print('OK')
"""


def main():
    import json
    origin["check_context"]()
    origin["settings"](origin["hostname"]())
    image = run("kubectl", "-n", origin["BETA"], "get", "deployment", "course", "-o",
                "jsonpath={.spec.template.spec.containers[0].image}")
    require(re.fullmatch(r"local\.invalid/daily-drill:[0-9a-f]{40}", image), "Use the reviewed Mac image.")
    spec = {
        "restartPolicy": "Never", "activeDeadlineSeconds": 60, "automountServiceAccountToken": False,
        "enableServiceLinks": False, "securityContext": {"runAsNonRoot": True, "runAsUser": 65532,
                                                       "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [{
            "name": "probe", "image": image, "imagePullPolicy": "Never", "command": ["python", "-I", "-c", CHECK],
            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                "capabilities": {"drop": ["ALL"]}},
            "volumeMounts": [{"name": "rules", "mountPath": "/etc/cloudflared", "readOnly": True}],
            "resources": {"limits": {"cpu": "150m", "memory": "64Mi"}},
        }],
        "volumes": [{"name": "rules", "configMap": {"name": "beta-origin"}}],
    }
    pod = {"apiVersion": "v1", "kind": "Pod", "spec": spec, "metadata": {
        "generateName": "verify-path-", "namespace": ns, "labels": {"app": "connector", "role": "probe"}}}
    name = run("kubectl", "-n", ns, "create", "-f", "-", "-o", "name", stdin=json.dumps(pod))
    require(re.fullmatch("pod/verify-path-[a-z0-9]+", name), "Unexpected probe name.")
    try:
        for _ in range(40):
            phase = run("kubectl", "-n", ns, "get", name, "-o", "jsonpath={.status.phase}")
            if phase in ("Failed", "Succeeded"):
                break
            time.sleep(1)
        require(phase == "Succeeded" and run("kubectl", "-n", ns, "logs", name) == "OK",
                "Check the beta proxy, TLS and connector isolation.")
        print("Connector namespace reached the protected HTTPS endpoint. Direct app, database and alpha connections blocked.")
    finally:
        run("kubectl", "-n", ns, "delete", name, "--wait=false")


if __name__ == "__main__":
    main()
