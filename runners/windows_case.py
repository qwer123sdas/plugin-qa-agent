"""Run a separate, inference-free PowerShell case in the verified MXC sandbox."""

from pathlib import PureWindowsPath
import re
from time import monotonic
from uuid import uuid4

from . import preflight
from .budget import remaining
from .contracts import ContractError
from .integrity import sha256
from .journal import read, write


def verify_powershell_read(records, contract, contract_sha, cli_version):
    """Reconcile the dedicated RPC transcript with the sandbox and fixture receipts."""
    start, request, reply, result = (records[name] for name in
                                     ("start", "rpc-request", "rpc-response", "result"))
    run_id = start["run_id"]
    policy = {"type": contract["sandbox"], "networkAccess": contract["network_access"]}
    origin = {"run_id": run_id, "plan_sha256": contract_sha, "actor": contract["actor"], "rpc_id": 40}
    rpc = request["request"]
    params = rpc["params"]
    checks = result["checks"]
    profile = checks["windows_profile"]
    executable, *args = params["command"]
    executable = PureWindowsPath(executable)
    marker = f"PLUGIN_QA_CASE_{run_id}"
    valid = (
        re.fullmatch(r"[a-f0-9]{32}", run_id) and start == origin
        and all(all(row.get(key) == value for key, value in origin.items()) for row in (request, reply, result))
        and rpc["id"] == reply["reply_id"] == 40 and rpc["method"] == "command/exec"
        and executable.is_absolute()
        and tuple(part.lower() for part in executable.parts[-4:]) ==
        ("system32", "windowspowershell", "v1.0", "powershell.exe")
        and args == ["-NoProfile", "-NonInteractive", "-Command",
                     f"Get-Content -LiteralPath '{contract['fixture']}'"]
        and params["sandboxPolicy"] == policy == {"type": "readOnly", "networkAccess": False}
        and PureWindowsPath(params["cwd"]).is_absolute() and PureWindowsPath(params["cwd"]).name == "workspace"
        and type(params["timeoutMs"]) is int and 0 < params["timeoutMs"] <= 3000
        and type(reply["exit_code"]) is int and reply["exit_code"] == contract["required_exit_code"] == 0
        and reply["rpc_error_code"] is None and reply["marker"] == marker
        and reply["fixture_sha256"] == sha256(marker.encode("ascii") + b"\n")
        and reply["status"] == result["status"] == checks["sandbox_engine"]["status"] == profile["status"] == "PASS"
        and profile["requested"] == profile["cli_argument"] == profile["config_read"] == "mxc"
        and profile["sandbox_mode"] == "read-only" and profile["approval_policy_read"] == "never"
        and profile["cli_version"] == cli_version and "app-server" in profile["probe_command"]
        and checks["powershell_read"]["command"][0] == str(executable)
        and checks["powershell_read"]["rpc_id"] != rpc["id"]
        and checks["write_denial"]["unchanged"] is True and checks["write_denial"]["exit_code"] == 1
        and checks["network_denial"]["exit_code"] == 13 and result["runtime_model_calls"] == 0
        and all(checks[name]["sandbox_policy"] == policy for name in ("write_denial", "network_denial"))
    )
    if not valid:
        raise ContractError("WINDOWS_CASE_EVIDENCE_INVALID", "Dedicated PowerShell execution is unverified")
    return {"check_id": contract["case_id"], "status": "PASS", **origin}


def powershell_read(request, directory, case_plan_sha256):
    if request.windows_profile != "mxc" or request.sandbox_mode != "read-only":
        raise ValueError("The PowerShell case requires the read-only MXC profile")
    directory.mkdir(parents=True, exist_ok=False)
    run_id = uuid4().hex
    rpc_id = 40
    fixture = "powershell-case.txt"
    marker = f"PLUGIN_QA_CASE_{run_id}"
    origin = {"run_id": run_id, "plan_sha256": case_plan_sha256,
              "actor": "qa_runner/codex_app_server", "rpc_id": rpc_id}
    start = monotonic()
    policy = {"type": "readOnly", "networkAccess": False}

    def prepare_workspace(workspace):
        (workspace / fixture).write_bytes(marker.encode("ascii") + b"\n")

    def verified_action(process, lines, deadline, workspace, powershell):
        params = {
            "command": [powershell, "-NoProfile", "-NonInteractive", "-Command",
                        f"Get-Content -LiteralPath '{fixture}'"],
            "cwd": str(workspace),
            "timeoutMs": max(1, int(1000 * remaining(deadline, 3, "windows_case"))),
            "sandboxPolicy": policy,
        }
        command = {"id": rpc_id, "method": "command/exec", "params": params}
        write(directory / "rpc-request.json", {**origin, "request": command})
        reply = preflight.rpc(process, lines, deadline, "command/exec", params, rpc_id)
        result = reply.get("result")
        exit_code = result.get("exitCode") if isinstance(result, dict) else None
        stdout = result.get("stdout") if isinstance(result, dict) else None
        observed = isinstance(stdout, str) and stdout.splitlines() == [marker]
        write(directory / "rpc-response.json", {
            **origin, "reply_id": reply.get("id"), "exit_code": exit_code,
            "marker": marker if observed else None,
            "rpc_error_code": reply["error"].get("code") if isinstance(reply.get("error"), dict) else None,
            "fixture_sha256": sha256((workspace / fixture).read_bytes()),
            "status": "PASS" if observed and type(exit_code) is int and exit_code == 0 else "FAIL",
        })

    write(directory / "start.json", origin)
    checks = preflight.inspect(request, directory, set(), prepare_workspace=prepare_workspace,
                               verified_action=verified_action)
    receipt = directory / "rpc-response.json"
    exit_status = read(receipt)["status"] if receipt.is_file() else "BLOCKED"
    if checks.get("sandbox_engine", {}).get("status") != "PASS":
        exit_status = "BLOCKED"
    result = {**origin, "status": exit_status, "checks": checks, "elapsed_seconds": monotonic() - start,
              "runtime_model_calls": 0, "cost": "NOT_OBSERVABLE"}
    if receipt.is_file():
        result["rpc_response_sha256"] = sha256(receipt.read_bytes())
    write(directory / "result.json", result)
    return result
