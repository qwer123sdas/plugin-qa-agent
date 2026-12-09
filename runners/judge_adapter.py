"""Stateless judge adapters. Only the orchestrator can read and write local evidence."""

from dataclasses import dataclass
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .contracts import strict_json
from .integrity import UNKNOWN


class JudgeError(ValueError):
    """A fixed error code that can be persisted without exposing service data."""


@dataclass(frozen=True)
class JudgeOutput:
    payload: dict
    model: str
    usage: dict | str = UNKNOWN


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def openai_judge(model, instructions, data):
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise JudgeError("JUDGE_AUTH_UNAVAILABLE")
    request = Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps({
            "model": model, "instructions": instructions, "input": json.dumps(data, ensure_ascii=False),
            "tools": [], "store": False, "max_output_tokens": 4096, "text": {"format": {"type": "json_object"}},
        }).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=60) as response:
            record = strict_json(response.read(1_048_577))
    except HTTPError as error:
        error.close()
        if error.code in (401, 403):
            raise JudgeError("JUDGE_AUTH_FAILED") from None
        raise JudgeError("JUDGE_HTTP_ERROR") from None
    except (URLError, TimeoutError, OSError):
        raise JudgeError("JUDGE_TRANSPORT_ERROR") from None

    if record["status"] != "completed":
        raise JudgeError("JUDGE_INCOMPLETE")
    text = [part["text"] for item in record["output"] if item["type"] == "message"
            for part in item["content"] if part["type"] == "output_text"]
    if len(text) != 1:
        raise JudgeError("JUDGE_INVALID_OUTPUT")
    usage = record.get("usage") or {}
    observed = {key: usage[key] for key in ("input_tokens", "output_tokens", "total_tokens")
                if type(usage.get(key)) is int and usage[key] >= 0}
    return JudgeOutput(strict_json(text[0]), record["model"], observed or UNKNOWN)
