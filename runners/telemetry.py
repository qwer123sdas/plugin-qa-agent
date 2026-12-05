"""Collect only the Codex telemetry fields used as local PoC evidence."""

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread


def attributes(record):
    return {
        item["key"]: item["value"].get("stringValue")
        for item in record.get("attributes", [])
    }


def evidence(payload):
    for resource in payload.get("resourceMetrics", []):
        for scope in resource.get("scopeMetrics", []):
            for metric in scope.get("metrics", []):
                if metric["name"] != "codex.skill.injected":
                    continue
                for point in metric.get("sum", {}).get("dataPoints", []):
                    tags = attributes(point)
                    yield {
                        "name": metric["name"], "count": point.get("asInt"),
                        "time_unix_nano": point.get("timeUnixNano"),
                        **{key: tags.get(key) for key in ("skill", "status", "invoke_type", "model_slug")},
                    }
    for resource in payload.get("resourceLogs", []):
        for scope in resource.get("scopeLogs", []):
            for record in scope.get("logRecords", []):
                tags = attributes(record)
                name = tags.get("event.name")
                if name == "codex.user_prompt" and isinstance(tags.get("prompt"), str):
                    yield {
                        "name": name, "time_unix_nano": record.get("timeUnixNano"),
                        "prompt_sha256": hashlib.sha256(tags["prompt"].encode("utf-8")).hexdigest(),
                    }


@contextmanager
def collect():
    rows = []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.path not in ("/v1/metrics", "/v1/logs") or not 0 < length <= 4_000_000:
                    self.send_error(400)
                    return
                self.connection.settimeout(3)
                rows.extend(evidence(json.loads(self.rfile.read(length))))
            except (ValueError, KeyError, TypeError, OSError):
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        port = server.server_address[1]
        flags = ["-c", "otel.log_user_prompt=true"]
        for name, path in (("metrics_exporter", "metrics"), ("exporter", "logs")):
            flags += ["-c", f'otel.{name}={{otlp-http={{endpoint="http://127.0.0.1:{port}/v1/{path}",protocol="json"}}}}']
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield flags, rows
        finally:
            server.shutdown()
            thread.join()
