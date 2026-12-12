"""Stateless judge adapters. Only the orchestrator can read and write local evidence."""

from dataclasses import dataclass
from http.client import HTTPException
import json
import os
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .contracts import strict_json
from .integrity import UNKNOWN
from .judge_rubric import JUDGMENT_SCHEMA


OPENAI_SETTINGS = {
    "endpoint": "https://api.openai.com/v1/responses",
    "timeout_seconds": 60,
    "max_output_tokens": 4096,
    "store": False,
    "tools": [],
    "format": "json_schema",
    "schema_name": "plugin_qa_judgments",
    "strict": True,
}
USAGE_FIELDS = ("input_tokens", "output_tokens", "total_tokens")
PROVIDER_ERROR_CODES = frozenset({
    "insufficient_quota", "rate_limit_exceeded", "billing_hard_limit_reached",
    "invalid_api_key", "invalid_request_error", "model_not_found", "permission_denied",
    "requests", "tokens",
})


class JudgeError(ValueError):
    """A fixed error code that can be persisted without exposing service data."""

    def __init__(self, code, *, model=UNKNOWN, usage=UNKNOWN, http_status=None, request_state="unknown",
                 provider_code=None, provider_type=None, retry_after_seconds=None):
        super().__init__(code)
        self.model = model
        self.usage = usage
        self.http_status = http_status
        self.request_state = request_state
        self.provider_code = provider_code
        self.provider_type = provider_type
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class JudgeOutput:
    payload: dict
    model: str
    usage: dict | str = UNKNOWN


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def openai_judge(model, instructions, data):
    return structured_response(model, instructions, data, OPENAI_SETTINGS["schema_name"], JUDGMENT_SCHEMA)


def structured_response(model, instructions, data, schema_name, schema):
    key = os.environ.get("CODEX_API_KEY")
    if not key:
        raise JudgeError("JUDGE_AUTH_UNAVAILABLE", request_state="not_started")
    settings = OPENAI_SETTINGS
    request = Request(
        settings["endpoint"],
        data=json.dumps({
            "model": model, "instructions": instructions,
            "input": json.dumps(data, ensure_ascii=False),
            "tools": settings["tools"], "store": settings["store"],
            "max_output_tokens": settings["max_output_tokens"],
            "text": {"format": {"type": settings["format"], "name": schema_name,
                                "strict": settings["strict"], "schema": schema}},
        }).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    # Stop reading a slow stream once the request deadline has passed.
    timeout = settings["timeout_seconds"]
    deadline = monotonic() + timeout
    limit = 1_048_576
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            body = bytearray()
            while True:
                chunk = response.read1(min(65536, limit + 1 - len(body)))
                if monotonic() >= deadline:
                    raise JudgeError("JUDGE_TIMEOUT")
                body.extend(chunk)
                if len(body) > limit:
                    raise JudgeError("JUDGE_INVALID_OUTPUT")
                if not chunk:
                    break
    except HTTPError as error:
        fields = {}
        try:
            # Only retain known machine-readable values. Provider messages can include request data.
            if error.code == 429 and error.headers is not None:
                retry = error.headers.get("Retry-After", "")
                if retry.isascii() and retry.isdecimal() and len(retry) <= 9:
                    fields["retry_after_seconds"] = int(retry)
            if error.code in (401, 403, 404, 429) and error.fp is not None:
                read_chunk = getattr(error.fp, "read1", error.fp.read)
                payload = strict_json(read_chunk(8192))
                detail = payload.get("error", {})
                for field in ("code", "type"):
                    value = detail.get(field)
                    if isinstance(value, str) and value in PROVIDER_ERROR_CODES:
                        fields[f"provider_{field}"] = value
        except (OSError, ValueError, AttributeError, HTTPException):
            pass
        finally:
            error.close()
        code = {401: "JUDGE_AUTH_FAILED", 403: "JUDGE_AUTH_FAILED",
                408: "JUDGE_TIMEOUT", 429: "JUDGE_RATE_LIMIT", 504: "JUDGE_TIMEOUT"}
        raise JudgeError(code.get(error.code, "JUDGE_HTTP_ERROR"), http_status=error.code,
                         request_state="rejected" if error.code in (401, 403, 429) else "unknown", **fields) from None
    except TimeoutError:
        raise JudgeError("JUDGE_TIMEOUT") from None
    except URLError as error:
        code = "JUDGE_TIMEOUT" if isinstance(error.reason, TimeoutError) else "JUDGE_TRANSPORT_ERROR"
        raise JudgeError(code) from None
    except (OSError, HTTPException):
        raise JudgeError("JUDGE_TRANSPORT_ERROR") from None

    try:
        observed = strict_json(bytes(body))
    except ValueError:
        raise JudgeError("JUDGE_INVALID_JSON") from None
    if not isinstance(observed, dict):
        raise JudgeError("JUDGE_INVALID_OUTPUT")
    model = observed.get("model", UNKNOWN)
    usage = observed_usage(observed.get("usage"))
    try:
        if observed["status"] == "failed":
            raise JudgeError("JUDGE_API_ERROR")
        if observed["status"] != "completed":
            raise JudgeError("JUDGE_INCOMPLETE")
        parts = [part for item in observed["output"] if item["type"] == "message" for part in item["content"]]
        if any(part["type"] == "refusal" for part in parts):
            raise JudgeError("JUDGE_REFUSED")
        texts = [part["text"] for part in parts if part["type"] == "output_text"]
        if len(texts) != 1 or not isinstance(texts[0], str):
            raise JudgeError("JUDGE_INVALID_OUTPUT")
        try:
            payload = strict_json(texts[0])
        except ValueError:
            raise JudgeError("JUDGE_INVALID_JSON") from None
    except JudgeError as error:
        raise JudgeError(str(error), model=model, usage=usage,
                         request_state="processed" if observed.get("status") in ("completed", "failed", "incomplete")
                         else "unknown") from None
    except (KeyError, TypeError):
        raise JudgeError("JUDGE_INVALID_OUTPUT", model=model, usage=usage,
                         request_state="processed" if observed.get("status") == "completed" else "unknown") from None
    return JudgeOutput(payload, model, usage)


def observed_usage(usage):
    if not isinstance(usage, dict):
        return UNKNOWN
    observed = {key: usage[key] for key in USAGE_FIELDS if type(usage.get(key)) is int and usage[key] >= 0}
    return observed or UNKNOWN
