"""Local app-server and telemetry helpers for subprocess regression tests."""

from http.client import HTTPConnection
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit


def send_fixture_telemetry(args, payload):
    endpoint = urlsplit(next(re.search(r'endpoint="([^"]+)"', arg)[1]
                             for arg in args if "otel.metrics_exporter=" in arg))
    for attempt in range(3):
        connection = HTTPConnection(endpoint.hostname, endpoint.port, timeout=3)
        try:
            connection.request("POST", endpoint.path, body=json.dumps(payload).encode(),
                               headers={"Content-Type": "application/json"})
            with connection.getresponse() as reply:
                assert reply.status == 200
                reply.read()
            return
        except ConnectionResetError:
            if attempt == 2:
                # The collector can receive the event even when the HTTP reply is lost.
                # Runtime evidence still requires the event on the collector side.
                print("Fixture telemetry acknowledgment unavailable after three resets",
                      file=sys.stderr, flush=True)
                return
            print("Retrying fixture loopback after a connection reset", file=sys.stderr, flush=True)
            time.sleep(0.05 * (attempt + 1))
        finally:
            connection.close()


def app_server():
    for line in sys.stdin:
        call = json.loads(line)
        if "id" not in call:
            continue
        result = {}
        if call["method"] == "skills/list":
            paths = Path(call["params"]["cwds"][0]).glob(".agents/skills/*/SKILL.md")
            result["data"] = [{"skills": [{"name": p.parent.name, "path": str(p), "enabled": True} for p in paths],
                               "errors": []}]
        elif call["method"] == "command/exec":
            # Exercise the actual fixed local probe commands with the app-server fixture protocol.
            completed = subprocess.run(call["params"]["command"], cwd=call["params"]["cwd"],
                                       capture_output=True, text=True, timeout=5)
            result = {"exitCode": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}
        print(json.dumps({"id": call["id"], "result": result}), flush=True)
    return 0
