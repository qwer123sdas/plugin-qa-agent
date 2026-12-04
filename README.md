# Plugin QA Agent

Phase 1 prepares a Python orchestrator and a Codex CLI runner for one smoke case. The target configuration and JSONL dataset hold the Plugin-specific invocation and expectations. The runner records execution status and evidence. Response evaluation, repair, regression, publishing, and ChatGPT Host QA are outside this phase.

## Environment

- Python 3.11 or later and Codex CLI 0.174.0. The runner checks the CLI version before sending input. Reverify the command and isolation settings before updating the version in the config.
- On Windows, the runner prefers a native Codex executable. It also supports the official npm installation through its Node.js entry point, independently of the PowerShell script execution policy.
- Preserve the STEP 2 source package, its metadata, and the workspace Skill copy byte for byte, including line endings. Install the project dependency from this directory.

```powershell
python -m pip install -e .
python -m py_compile run_qa.py runners/__init__.py runners/codex_runner.py tests/test_codex_runner.py
python -m unittest discover -s tests -v
python run_qa.py --help
```

## Isolation

Each run stages only the verified Skill directory under `.agents/skills/<skill-name>/` in a new temporary directory outside the QA project. The runner gives the child a temporary Codex home and an allowlisted process environment, skips user configuration and rules, disables bundled Skills, plugins and hooks, and limits project-root discovery to the runtime directory. Each invocation uses a fresh ephemeral thread and requests read-only sandboxing with approvals disabled. Host-managed Codex settings and the effective OS sandbox still depend on the execution account and machine.

Windows Skill discovery can use the actual OS account profile independently of environment variables. The runner checks the Windows Known Folder path and refuses to launch when that profile's `.agents/skills` contains entries. Use a clean Windows QA account if that check blocks a run. Keep machine-managed Skill roots and Codex settings in scope when verifying the QA host.

The Windows runner explicitly selects the unelevated sandbox backend. In the STEP 3 local probe, a synthetic write succeeded with a read-only policy and no explicit Windows backend. With the unelevated backend selected, both the read and write probes failed to launch with `CreateRestrictedToken failed: 87`. Verify that the QA account can start a restricted process and that read-only mode blocks writes before running the target.

STEP 3 used `codex app-server` with the runner's Skill-related settings and a fresh Codex home. `skills/list` returned only the enabled Skill at the staged path, with no discovery errors. A separate local `codex debug prompt-input` check with a synthetic Skill confirmed that a marker in an ancestor `AGENTS.md` was absent from the rendered prompt. These checks cover discovery and initial prompt construction. Actual Skill injection and OS sandbox enforcement require runtime verification.

Codex CLI 0.174.0 passes the `exec` prompt as text to the runtime. Its Skill resolver recognizes an unambiguous `$skill-name` in text. The runner sends the mention and case input via stdin. [CLI input source](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/lib.rs#L992) and [Skill selection source](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/skills/src/selection.rs#L29).

## STEP 4

Supply `CODEX_API_KEY` via the execution environment from an authorized secret store. The isolated Codex home does not reuse the normal Codex login. Keep the key out of shell history, project files and logs. Run the following after the environment prerequisites are met.

```powershell
python run_qa.py --target prompt-coach --mode smoke
```

The command validates the configuration, snapshot, runtime copy and smoke record before launch. It checks the source package against the STEP 2 file manifest and the complete Skill directory against its source counterpart. A run records the aggregate SHA-256 of the sorted JSON map of source-relative paths to file sizes and digests.

A run prints its ID, execution status, and metadata path. `exited_zero` records a zero process exit code with no terminal failure event. Skill loading and evaluation have independent metadata fields. Each run keeps available stdout, stderr, emitted JSONL events, and any nonempty final response under its ID. The runner also retains version-probe diagnostics on failure or timeout. Output bytes are preserved except for credential redaction. Partial JSONL stays in stdout. On Windows, the runner attaches the child to a Job Object after launch and uses `taskkill /T` as a fallback if job-based termination is unavailable. Timeout metadata records which termination method succeeded and whether cleanup remains unconfirmed. Treat captured output as untrusted and keep it in the ignored artifact directories.

STEP 3 covers CLI setup, snapshot integrity, unit tests, and local isolation probes. STEP 4 is the first target inference and can establish what the actual execution emitted. Verify ChatGPT Host behavior independently.
