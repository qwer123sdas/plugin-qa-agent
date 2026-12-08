"""Evaluate a Codex turn using only captured runtime evidence."""

import re

from .contracts import Axis


UNKNOWN = "NOT_OBSERVABLE"
EXECUTABLE = re.compile(r'^\s*(?:"([^"]+)"|\x27([^\x27]+)\x27|([^\s]+))')
PROVIDER_INIT_ERROR = re.compile(r"\b(?:0x)?8009001d\b", re.IGNORECASE)
HOST_BLOCKERS = {
    "executable_missing", "unsupported_cli_version", "version_probe_timeout",
    "isolation_unavailable", "authentication_unavailable", "authentication_failed",
    "usage_limited", "timeout", "environment_unavailable", "integrity_blocked",
}


def skill_injection(rows, skill_name):
    explicit = [row for row in rows if row.get("name") == "codex.skill.injected"
                and row.get("skill") == skill_name and row.get("invoke_type") == "explicit"]
    statuses = {row.get("status") for row in explicit}
    models = {row["model_slug"] for row in explicit if row.get("model_slug")}
    status = "FAIL" if "error" in statuses else "PASS" if "ok" in statuses else UNKNOWN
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
        return "BLOCKED" if required and all(command["host_error"] for command in commands
                                             if command["status"] == "FAIL") else "FAIL"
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
             response_contains=(), response_excludes=(), optional_tools=(), trace_errors=(), cli_exit_code=None):
    completed = any(event["type"] == "turn.completed" for event in events)
    turn_failed = any(event["type"] == "turn.failed" for event in events)
    if (execution_status == "exited_zero" or cli_exit_code == 0) and not turn_failed:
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
                           and messages[-1].rstrip("\r\n") == response.rstrip("\r\n") else "FAIL")
    commands = command_results(events, windows)
    required = {name: tool_status([command for command in commands if command["tool"] == name], True)
                for name in required_tools}
    optional_commands = [command for command in commands if command["tool"] not in required]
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

    checks = {
        Axis.CLI: cli,
        Axis.INJECTION: skill_loading,
        Axis.REQUIRED_TOOLS: required,
        Axis.OPTIONAL_TOOLS: optional,
        Axis.RESPONSE: response_status,
        Axis.EXPECTED: expected,
        Axis.SEMANTIC: UNKNOWN,
        Axis.ENVIRONMENT: environment,
    }
    evidence = [cli, skill_loading, response_status, checks["expected_behavior"], *required.values()]
    system_error = bool(trace_errors) or execution_status in {
        "unclassified_error", "cleanup_failed", "infrastructure_error", "runner_error", "interrupted",
        "integrity_failed",
    } or (execution_status == "exited_zero" and not completed)
    verdict = ("ERROR" if system_error else "BLOCKED" if host_blocked else "FAIL" if "FAIL" in evidence
               else "INCONCLUSIVE" if UNKNOWN in evidence else "PASS")
    return {"verdict": verdict, "checks": checks, "command_executions": commands,
            "response_assertions": assertions, "trace_errors": list(trace_errors),
            "warnings": [{"category": "optional_tool_failed", "tool": name}
                         for name, status in optional.items() if status == "FAIL"]}
