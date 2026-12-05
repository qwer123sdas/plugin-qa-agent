# Plugin QA Agent

The Python orchestrator runs a target's JSONL cases sequentially through Codex CLI. Each attempt uses a disposable runtime workspace and produces a separate evidence record. Runtime QA uses structured evidence and deterministic response assertions. ChatGPT Host QA remains a separate verification effort.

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

Each run stages only the verified Skill directory under `.agents/skills/<skill-name>/` in a new temporary directory outside the QA project. The child gets an allowlisted environment and disposable home, application-data and temp directories. On Windows, only `CODEX_HOME` points to a separately provisioned QA directory. The runner skips user configuration and rules, disables bundled Skills, plugins and hooks, and requests an ephemeral thread, read-only sandboxing and no approvals.

Windows Skill discovery can use the actual OS account profile independently of environment variables. The runner checks the Windows Known Folder path and refuses to launch when that profile's `.agents/skills` contains entries. Use a clean Windows QA account if that check blocks a run. Keep machine-managed Skill roots and Codex settings in scope when verifying the QA host.

The Windows runner selects the elevated sandbox backend. Codex stores its protected Windows sandbox state in the dedicated QA Codex home. Keep that home outside the project, temporary directories, and the personal Codex home. The first provisioning requires a new or empty directory. The runner reports disposable runtime cleanup errors as `cleanup_failed` and saves the available execution evidence.

## STEP 3 local verification

Use the same Windows QA account for provisioning and verification. Its account-level Skill directory must be empty. Keep machine-managed Skill roots and settings in scope when reviewing the discovery output.

```powershell
$env:PLUGIN_QA_WINDOWS_CODEX_HOME = Join-Path $env:LOCALAPPDATA 'PluginQaAgent\CodexHome'
python tests/verify_step3.py --sandbox-actions --provision
```

Approve the Windows administrator prompt if provisioning requires it. For subsequent verification of the provisioned home, run `python tests/verify_step3.py --sandbox-actions`. With neither option, the verifier checks local Skill discovery and prompt isolation without provisioning or issuing sandbox file commands. Verification records are written under `artifacts/metadata/step3-*`.

STEP 3 used `codex app-server` with the runner's Skill-related settings and a fresh Codex home. `skills/list` returned only the enabled Skill at the staged path, with no discovery errors. A separate local `codex debug prompt-input` check with a synthetic Skill confirmed that a marker in an ancestor `AGENTS.md` was absent from the rendered prompt. These checks cover discovery and initial prompt construction. Actual Skill injection and OS sandbox enforcement require runtime verification.

Codex CLI 0.174.0 passes the `exec` prompt as text to the runtime. Its Skill resolver recognizes an unambiguous `$skill-name` in text. The runner sends the mention and case input via stdin. [CLI input source](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/exec/src/lib.rs#L992) and [Skill selection source](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/skills/src/selection.rs#L29).

## STEP 4

Authenticate using `CODEX_API_KEY` from an authorized secret store or a file-based Codex login in the dedicated Windows QA home. Personal Codex configuration is excluded from the runtime. Keep credentials out of shell history, project files and logs. Run the following after the environment prerequisites are met.

```powershell
python run_qa.py --target prompt-coach --mode smoke
```

The command validates the configuration, snapshot, runtime copy and smoke record before launch. It checks the source package against the STEP 2 file manifest and the complete Skill directory against its source counterpart. Each runtime attempt creates an exclusive `artifacts/metadata/<run-id>/` directory. Its integrity checkpoints preserve:

- Per-file source and Workspace Skill SHA-256, raw source metadata and JSONL dataset SHA-256, and the selected input, expectations and exact stdin digests. The aggregate manifest and expectations use sorted-key JSON encoded as UTF-8.
- The Workspace file manifest immediately after copying, before launching, and before cleanup. A separate process-exit record captures the child return code and any timeout termination method.
- A terminal integrity record with the final protected file digests and cleanup outcome. The regular run metadata and batch report show original integrity, execution integrity, evidence completeness, and Runtime QA separately. A batch succeeds only when all non-skipped attempts retain complete integrity evidence and the final QA results pass.

An initial marker without a terminal record means final evidence is `NOT_OBSERVABLE` and the integrity review is `BLOCKED`. A hard stop or storage failure can prevent recording the precise cause. If only the final run metadata cannot be written, the batch can still link the terminal integrity record and the captured output.

A run prints its ID, CLI execution status, QA verdict, and metadata path. `exited_zero` records a zero process exit code with no terminal failure event. Each run keeps available stdout, stderr, emitted JSONL events, and any nonempty final response under its ID. The runner also retains version-probe diagnostics on failure or timeout. Output bytes are preserved except for credential redaction. The QA evaluation records the line numbers of malformed JSONL in stdout. On Windows, the runner attaches the child to a Job Object after launch and uses `taskkill /T` as a fallback if job-based termination is unavailable. Timeout metadata records the termination attempt. Treat captured output as untrusted and keep it in the ignored artifact directories.

Set `PLUGIN_QA_CAPTURE_TELEMETRY=1` to capture evidence of explicit Skill injection and the hash of the input recorded by Codex. The optional OTLP receiver binds to loopback for the duration of the run and saves only the selected Skill metrics and prompt hash. The [STEP 4 report](reports/runtime-poc-report.md) records the observed Windows shell limitation and the separate runtime verdicts.

STEP 3 covers CLI setup, snapshot integrity, unit tests, and local isolation probes. STEP 4 is the first target inference and can establish what the actual execution emitted. Verify ChatGPT Host behavior independently.

## STEP 5 batch QA

```powershell
$env:PLUGIN_QA_WINDOWS_CODEX_HOME = Join-Path $env:LOCALAPPDATA 'PluginQaAgent\CodexHome'
$env:PLUGIN_QA_CAPTURE_TELEMETRY = '1'
python run_qa.py --target prompt-coach --mode smoke --dataset datasets/prompt-coach/step5-runtime.jsonl
```

Omit `--dataset` to use the target's existing smoke dataset. The runner validates all rows and rejects duplicate IDs before preflight. One batch targets one configured Skill. Each row retains `test_id`, `invocation`, `input`, and `expected`. Rows may also declare these fields.

| Field | Behavior |
|---|---|
| `target_id`, `skill_name` | When present, must match the selected target configuration. |
| `required_tools`, `optional_tools` | Disjoint lists of lowercase observed launcher names without file extensions, such as `cmd` and `powershell`. Undeclared commands are reported as optional. Inner commands embedded in shell code require independently observable evidence. |
| `environment` | Supports `platform` (`win32`, `linux`, `darwin`), `network`, and `required_env`. The runner checks variable presence without exporting arbitrary variables. Sandboxed network requirements are blocked by the read-only policy. |
| `expected.response_contains`, `expected.response_excludes` | Lists of case-sensitive literal assertions evaluated against the verified final response. The existing prose expectations remain available for manual review. A legacy case without executable assertions is inconclusive when other checks pass. |
| `timeout_seconds` | Positive per-attempt override. The configuration supplies the default. |
| `retry` | Defaults to one attempt. To retry a classified timeout, declare `on: ["timeout"]` and `max_attempts: 2` or `3`. Each attempt receives a new ID. |
| `skip_reason` | Explicit reason for excluding the case. |

Preflight verifies the CLI version, credential configuration, audited Skill files, temporary workspace, and artifact storage. On Windows it checks a CMD file read and both PowerShell startup and file read using the Codex app server and the same read-only policy. A common prerequisite blocks the batch before target execution. A failed shell probe blocks only cases that require that shell. Credential validity still depends on the runtime response.

The command writes `preflight.json`, `batch.json`, and `report.md` under `artifacts/metadata/batch-<id>/`. Cases and attempts link to their own evidence. Reports aggregate observed CLI token counts across attempts and record costs as `NOT_OBSERVABLE`. Configure telemetry to verify explicit Skill injection.

| QA verdict | Meaning |
|---|---|
| `PASS` | The CLI turn, explicit Skill injection, required commands, final response, configured assertions, and required integrity checks are verified. Optional tool failures are warnings. |
| `FAIL` | Runtime evidence shows a Skill injection, required command, final response, or configured assertion failure. |
| `BLOCKED` | A required capability or prerequisite was unavailable, including a known host error or timeout. |
| `ERROR` | The runner, execution system, or required trace failed. |
| `INCONCLUSIVE` | A required assertion or signal lacks evidence. |
| `SKIPPED` | The row explicitly excludes execution. |

Batch exit codes are `0` when at least one case passed and all other cases passed or were explicitly skipped, `1` for other completed batches without errors, `2` for errors or invalid input, and `130` for interruption during a case.

Run `python -B -m unittest discover -s tests -v` for unit tests and the STEP 4 replay when local STEP 4 artifacts are present. The [STEP 5 report](reports/step5-runtime-qa.md) records separate results for fixtures, preserved traces, and live Runtime QA.
