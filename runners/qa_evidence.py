"""Evaluate a Codex turn using only captured runtime evidence."""

import re

from .contracts import Axis, SCHEMA_VERSION, strict_json


UNKNOWN = "NOT_OBSERVABLE"
EXECUTABLE = re.compile(r'^\s*(?:"([^"]+)"|\x27([^\x27]+)\x27|([^\s]+))')
PROVIDER_INIT_ERROR = re.compile(r"\b(?:0x)?8009001d\b", re.IGNORECASE)
HOST_BLOCKERS = {
    "executable_missing", "unsupported_cli_version", "version_probe_timeout",
    "isolation_unavailable", "authentication_unavailable", "authentication_failed",
    "usage_limited", "rate_limited", "transient_network_error", "timeout",
    "environment_unavailable", "integrity_blocked", "launch_blocked", "budget_exhausted",
}
HOST_CATEGORIES = dict.fromkeys(HOST_BLOCKERS, "RUNTIME_ENV") | {
    "authentication_unavailable": "AUTH", "authentication_failed": "AUTH",
    "usage_limited": "QUOTA", "rate_limited": "RATE_LIMIT", "transient_network_error": "NETWORK",
    "timeout": "TIMEOUT", "budget_exhausted": "BUDGET_EXHAUSTED",
    "integrity_blocked": "INTEGRITY_UNAVAILABLE",
}
SYSTEM_CATEGORIES = {"TRACE_SCHEMA", "INTEGRITY", "EVIDENCE_STORAGE", "CHILD_PROCESS"}
JSON_TYPES = {
    "object": (dict,), "array": (list,), "string": (str,), "boolean": (bool,),
    "integer": (int,), "number": (int, float), "null": (type(None),),
}
TERMINALS = {"turn.completed", "turn.failed"}


def event_schema_valid(event):
    if not isinstance(event, dict) or not isinstance(event.get("type"), str) or not event["type"]:
        return False
    kind = event["type"]
    if kind in {"item.started", "item.updated", "item.completed"}:
        item = event.get("item")
        if not isinstance(item, dict) or not isinstance(item.get("type"), str) or not item["type"]:
            return False
        if item["type"] == "agent_message":
            return isinstance(item.get("text"), str)
        if item["type"] == "command_execution":
            return (
                isinstance(item.get("id"), str) and bool(item["id"])
                and isinstance(item.get("command"), str) and bool(item["command"].strip())
                and item.get("status") in ("in_progress", "completed", "failed")
                and (item.get("exit_code") is None or type(item["exit_code"]) is int)
                and ("aggregated_output" not in item or isinstance(item["aggregated_output"], str))
            )
    if kind == "turn.completed" and "usage" in event:
        usage = event["usage"]
        return isinstance(usage, dict) and all(
            type(usage[key]) is int and usage[key] >= 0
            for key in ("input_tokens", "cached_input_tokens", "output_tokens") if key in usage
        )
    return True


def validate_response_schema(schema):
    if not isinstance(schema, dict) or schema.get("type") not in tuple(JSON_TYPES):
        raise ValueError("response_schema requires a supported type")
    kind = schema["type"]
    allowed = {"type"}
    if kind == "object":
        allowed.update(("properties", "required", "additionalProperties"))
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if (not isinstance(properties, dict) or not isinstance(required, list)
                or any(not isinstance(key, str) or key not in properties for key in required)
                or len(set(required)) != len(required) or type(schema.get("additionalProperties", True)) is not bool):
            raise ValueError("Invalid object rules in response_schema")
        for child in properties.values():
            validate_response_schema(child)
    elif kind == "array":
        allowed.add("items")
        if "items" in schema:
            validate_response_schema(schema["items"])
    if schema.keys() - allowed:
        raise ValueError("Unsupported response_schema keywords")


def matches_schema(value, schema):
    if type(value) not in JSON_TYPES[schema["type"]]:
        return False
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        return (all(key in value for key in schema.get("required", ()))
                and (schema.get("additionalProperties", True) or not value.keys() - properties.keys())
                and all(matches_schema(value[key], child) for key, child in properties.items() if key in value))
    if isinstance(value, list) and "items" in schema:
        return all(matches_schema(item, schema["items"]) for item in value)
    return True


def headings(response):
    result = []
    fence = None
    for line in response.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif match := re.match(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$", line):
            result.append(re.sub(r"[ \t]+#+$", "", match[1]).strip())
    return tuple(result)


def skill_injection(rows, skill_name):
    explicit = [row for row in rows if row.get("name") == "codex.skill.injected"
                and row.get("skill") == skill_name and row.get("invoke_type") == "explicit"]
    statuses = {row.get("status") for row in explicit}
    models = {row["model_slug"] for row in explicit if row.get("model_slug")}
    status = ("INCONCLUSIVE" if {"ok", "error"} <= statuses else
              "FAIL" if "error" in statuses else "PASS" if "ok" in statuses else UNKNOWN)
    return status, next(iter(models)) if len(models) == 1 else UNKNOWN


def tool_name(command):
    if not isinstance(command, str) or not (match := EXECUTABLE.match(command)):
        return UNKNOWN
    name = next(name for name in match.groups() if name is not None)
    name = re.split(r"[/\\]+", name)[-1].casefold()
    return re.sub(r"\.(exe|cmd|bat|ps1)$", "", name) if name else UNKNOWN


def command_results(events, windows):
    commands = {}
    for line_number, event in enumerate(events, start=1):
        item = event.get("item")
        if not isinstance(item, dict) or item.get("type") != "command_execution":
            continue
        if event["type"] not in {"item.started", "item.updated", "item.completed"}:
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            continue
        command = commands.setdefault(item_id, {
            "id": item_id, "tool": UNKNOWN, "status": UNKNOWN, "exit_code": UNKNOWN,
            "trace_line": line_number, "reported_status": UNKNOWN, "host_error": None,
            "error_message": None,
        })
        name = tool_name(item.get("command"))
        if name != UNKNOWN:
            command["tool"] = name
        status = item.get("status")
        if status in ("in_progress", "completed", "failed"):
            command["reported_status"] = status
        if event["type"] != "item.completed":
            continue
        command["trace_line"] = line_number
        exit_code = item.get("exit_code")
        if type(exit_code) is int:
            command["exit_code"] = exit_code
        if status == "failed" or (type(exit_code) is int and exit_code != 0):
            command["status"] = "FAIL"
        elif status == "completed" and exit_code == 0:
            command["status"] = "PASS"
        output = item.get("aggregated_output")
        if (windows and command["tool"] == "powershell" and type(exit_code) is int
                and exit_code in {-65536, 4294901760}
                and isinstance(output, str) and PROVIDER_INIT_ERROR.search(output.replace("\0", ""))):
            command["host_error"] = "0x8009001D"
            command["error_message"] = "Windows PowerShell initialization failed (0x8009001D)"
        elif command["status"] == "FAIL":
            command["error_message"] = output.strip()[:400] if isinstance(output, str) and output.strip() else UNKNOWN
    return list(commands.values())


def tool_status(commands, required):
    if not commands:
        return UNKNOWN if required else "NOT_APPLICABLE"
    statuses = {command["status"] for command in commands}
    if "FAIL" in statuses:
        return "BLOCKED" if required and any(command["host_error"] for command in commands) else "FAIL"
    return "PASS" if statuses == {"PASS"} else UNKNOWN


def expectation_result(response, response_status, response_contains, response_excludes):
    if response_status != "PASS" or not (response_contains or response_excludes):
        return UNKNOWN, []
    checks = [
        {"type": kind, "index": index, "status": "PASS" if (value in response) == present else "FAIL"}
        for kind, present, values in (
            ("response_contains", True, response_contains), ("response_excludes", False, response_excludes),
        )
        for index, value in enumerate(values)
    ]
    return ("FAIL" if any(check["status"] == "FAIL" for check in checks) else "PASS"), checks


def evaluate(events, execution_status, skill_loading, response, required_tools, windows,
             response_contains=(), response_excludes=(), optional_tools=(), trace_errors=(), cli_exit_code=None,
             *, response_sections=(), response_schema=None, forbidden_tools=(), integrity=None, output_errors=()):
    # The parser's offsets still refer to stdout when malformed rows were omitted.
    schema_errors = list(trace_errors) or [
        number for number, event in enumerate(events, start=1) if not event_schema_valid(event)
    ]
    events = [event for event in events if event_schema_valid(event)]
    terminals = [index for index, event in enumerate(events) if event["type"] in TERMINALS]
    invalid_order = bool(terminals) and (len(terminals) > 1 or any(
        event["type"].startswith("item.") for event in events[terminals[0] + 1:]
    ))
    completed = any(event["type"] == "turn.completed" for event in events)
    turn_failed = any(event["type"] == "turn.failed" for event in events)
    if execution_status == "exited_zero" and not turn_failed and cli_exit_code in (None, 0):
        cli = "PASS" if completed else UNKNOWN
    else:
        cli = "FAIL" if cli_exit_code is not None or turn_failed else UNKNOWN
    messages = [event["item"]["text"] for event in events
                if event["type"] == "item.completed" and isinstance(event.get("item"), dict)
                and event["item"].get("type") == "agent_message"
                and isinstance(event["item"].get("text"), str)]
    response_status = UNKNOWN
    if completed:
        response_status = ("PASS" if response and response.strip() and messages
                           and messages[-1].replace("\r\n", "\n").rstrip("\n")
                           == response.replace("\r\n", "\n").rstrip("\n") else "FAIL")
    commands = command_results(events, windows)
    required = {name: tool_status([command for command in commands if command["tool"] == name], True)
                for name in required_tools}
    optional_commands = [command for command in commands
                         if command["tool"] not in required and command["tool"] not in forbidden_tools]
    optional = {
        name: tool_status([command for command in optional_commands if command["tool"] == name], False)
        for name in sorted(set(optional_tools) | {command["tool"] for command in optional_commands})
    }
    for command in commands:
        command["required"] = command["tool"] in required
    host_blocked = execution_status in HOST_BLOCKERS or "BLOCKED" in required.values()
    host_limited = any(command["host_error"] for command in commands)
    environment = ("BLOCKED" if host_blocked else "DEGRADED" if host_limited
                   else "PASS" if cli == "PASS" else UNKNOWN)
    expected, assertions = expectation_result(response, response_status, response_contains, response_excludes)
    structure = schema = "NOT_APPLICABLE"
    if response_sections:
        structure = (UNKNOWN if response_status != "PASS" else
                     "PASS" if headings(response) == tuple(response_sections) else "FAIL")
    if response_schema is not None:
        schema = UNKNOWN
        if response_status == "PASS":
            try:
                schema = "PASS" if matches_schema(strict_json(response), response_schema) else "FAIL"
            except ValueError:
                schema = "FAIL"
    forbidden = {
        name: "FAIL" if any(command["tool"] == name and not command["host_error"] for command in commands)
        else "PASS" if cli == "PASS" and not schema_errors and not invalid_order else UNKNOWN
        for name in forbidden_tools
    }

    checks = {
        Axis.CLI: cli,
        Axis.INJECTION: skill_loading,
        Axis.REQUIRED_TOOLS: required,
        Axis.OPTIONAL_TOOLS: optional,
        Axis.RESPONSE: response_status,
        Axis.EXPECTED: expected,
        Axis.SEMANTIC: UNKNOWN,
        Axis.ENVIRONMENT: environment,
        Axis.TRACE_SCHEMA: "FAIL" if schema_errors or invalid_order else "PASS" if events else UNKNOWN,
        Axis.RESPONSE_STRUCTURE: structure,
        Axis.RESPONSE_SCHEMA: schema,
    }
    checks[Axis.FORBIDDEN_TOOLS] = forbidden
    integrity = integrity or {}
    errors = []
    if schema_errors or invalid_order:
        errors.append("TRACE_SCHEMA")
    if "FAIL" in integrity.values():
        errors.append("INTEGRITY")
    if output_errors:
        errors.append("EVIDENCE_STORAGE")
    if execution_status in {
        "unclassified_error", "cleanup_failed", "infrastructure_error", "runner_error", "interrupted",
        "integrity_failed",
    } or (execution_status == "exited_zero" and (not completed or cli != "PASS")):
        errors.append("CHILD_PROCESS" if execution_status != "integrity_failed" else "INTEGRITY")
    if host_blocked:
        if execution_status in HOST_CATEGORIES:
            errors.append(HOST_CATEGORIES[execution_status])
        if "BLOCKED" in required.values():
            errors.append("POWERSHELL_INIT")
    if skill_loading == "INCONCLUSIVE":
        errors.append("SKILL_INJECTION_CONFLICT")
    elif skill_loading == "FAIL":
        errors.append("SKILL_INJECTION")
    # A functional result requires trustworthy completion and confirmed injection.
    functional = UNKNOWN
    if (cli == skill_loading == "PASS" and not host_blocked and not errors
            and all(status == "PASS" for status in integrity.values())):
        criteria = [response_status, expected, structure, schema, *required.values(), *forbidden.values()]
        if not (response_contains or response_excludes):
            criteria.remove(expected)
        has_assertion = bool(response_sections or response_schema is not None
                             or response_contains or response_excludes or forbidden_tools)
        functional = ("FAIL" if "FAIL" in criteria else "PASS" if has_assertion and UNKNOWN not in criteria
                      else UNKNOWN)
        if "FAIL" in (response_status, expected, structure, schema):
            errors.append("PLUGIN_FUNCTION")
        if "FAIL" in (*required.values(), *forbidden.values()):
            errors.append("PLUGIN_INSTRUCTION")
    system_error = any(category in SYSTEM_CATEGORIES for category in errors)
    verdict = ("ERROR" if system_error else "BLOCKED" if host_blocked else
               "FAIL" if functional == "FAIL" or (cli == "PASS" and skill_loading == "FAIL") else
               "PASS" if functional == "PASS" else "INCONCLUSIVE")
    return {"schema_version": SCHEMA_VERSION, "verdict": verdict, "checks": checks, "integrity": integrity,
            "error_categories": list(dict.fromkeys(errors)), "plugin_function": functional,
            "command_executions": commands, "response_assertions": assertions, "trace_errors": schema_errors,
            "trace_invalid_order": invalid_order,
            "warnings": [{"category": "optional_tool_failed", "tool": name}
                         for name, status in optional.items() if status == "FAIL"]}
