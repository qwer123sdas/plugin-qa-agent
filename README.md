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
| `retry` | Defaults to one attempt. Set `max_attempts` to 2 or 3 and list `timeout`, `transient_network_error`, or both in `on` to retry those classifications after confirmed exit. Each attempt receives a new ID. |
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

See the [STEP 6.1 contract](docs/step6-1-contract.md) for plan approval, offline freezing, hash checks, and historical evidence replay.

## STEP 6.2 local registration

```powershell
python -B run_qa.py --target prompt-coach --mode register --release-id pluginrel_6b1218fff83081918f9139ea875987cf
python -B run_qa.py --target inventory-fixture --mode register --release-id pluginrel_00000000000000000000000000000001
```

Registration reads `original_source` and `source_metadata` from `targets/<id>.yaml`. Supply the release ID from the approved local baseline. Registration checks its format and exact match with the snapshot metadata, then compares every package path, size, and SHA-256 to the recorded manifest. The package, metadata, and target paths must stay within their configured roots without links or reparse points. Package paths use forward slashes.

The inventory lists the Plugin manifests, each `SKILL.md` directly under an individual Skill directory, declared reference documents and assets, and the full file manifest. It discovers Skills under the manifest's `skills` directory or under `skills/` by default. Reference sources come from `verification.declared_reference_documents` in the snapshot metadata. The inventory includes package-relative paths and raw file digests. Skill Markdown is treated as data.

The command returns 0 and prints the path to `artifacts/metadata/registration-<id>/registration.json` on success. Rejected registrations return 2 with a diagnostic and preserve the checks that were reached. Each attempt uses a new evidence directory. The operation is offline and leaves the source package and metadata in place. The test fixture exercises static registration with two Skills and one declared reference. Smoke mode uses the same package verification before preparing its configured Skill.

## STEP 6.3 local QA drafts

```powershell
python -B run_qa.py --target inventory-fixture --mode draft --skill formatter --fixture-response tests/fixtures/drafting/formatter-response.json --regression-dataset tests/fixtures/drafting/regression.jsonl
```

Draft mode verifies the registered snapshot and selects one Skill. The local adapter interface receives credential-filtered, line-numberable text from the selected Skill and its inventoried reference documents, plus existing regression IDs, source locations and hashes if a project-relative regression JSONL is supplied. Source text is treated as untrusted data. The CLI fixture adapter reads a JSON response from disk without a model call.

The response uses the STEP 6.1 requirement and assertion fields. Include one or more normal, exception and boundary cases, plus a regression case when a regression dataset is supplied. For each new case, supply its binding and a nested `case` with `invocation`, `input` and `expected`. Draft mode derives the required source locations from the linked requirements. Each assertion must name a populated expectation field and include a rubric. For a regression case, supply the original test ID and binding. The output points to the existing dataset row using its input and expectation hashes.

Each attempt writes a start marker under `artifacts/metadata/draft-<id>/`. A validated response returns 0 and writes a `DRAFT` receipt in `generation.json` with the case links, rubrics, ambiguities and required coverage gaps. Invalid responses return 2 with a `REJECTED` receipt. A handled interruption returns 130 and records `INTERRUPTED`. A hard stop during generation can leave only the start marker.

Every draft requires review and a separate STEP 6.1 approval before execution. The draft receipt cannot be supplied as a plan or approval spec. Freezing requires assertion coverage for every `must` and `forbidden` requirement through at least one non-skipped case. Requirements marked `unobservable` remain gaps. The fixture deliberately reports one gap. See the [STEP 6.3 verification report](reports/step6-3-draft-generation.md).

## STEP 6.4 execution evidence

Smoke and approved-plan batches write `run-profile.json` and `evidence-index.json` under `artifacts/metadata/<run-id>/`. The index uses STEP 6.1 artifact-relative references with byte lengths, SHA-256, and collection states. It links the process exit, QA verdict, integrity checkpoints, captured output, and Skill evidence. Batch preflight records a local `skills/list` observation for the staged Skill. The run records same-attempt injection evidence from telemetry. To collect it, set `PLUGIN_QA_CAPTURE_TELEMETRY=1`. A zero CLI exit with a missing injection signal remains inconclusive when the other checks pass.

Before inference, the runner writes `evidence-start.json` and a launch reservation. The artifact root permits another launch only after the previous reservation has a durable, confirmed process-exit checkpoint. A hard stop can leave a pending record and block subsequent batches using that root. Confirmed timeouts follow the existing dataset retry policy. The retry gets a new run ID with links to the first and previous attempts. Each attempt retains its own evidence.

See the [STEP 6.4 verification report](reports/step6-4-execution-evidence.md).

## STEP 6.5 deterministic checks and budgets

The evaluator records trace schema, CLI completion, environment, explicit Skill injection, response, and integrity independently. Conflicting same-attempt `explicit/ok` and `explicit/error` rows set the injection check to `INCONCLUSIVE`. A timeout can retain a passing injection check. A known required PowerShell initialization error blocks the case. The same error on an optional tool degrades the environment check and adds a warning. The batch's `plugin_function_failures` counts observed functional failures after trustworthy completion and injection. Use `verdict` and `error_categories` for QA and failure classification.

Optional fields under `expected` are included in the frozen expectation hash.

| Field | Behavior |
|---|---|
| `response_sections` | Exact list of Markdown ATX heading titles in order, with heading count enforced. Fenced code is ignored. |
| `response_schema` | Validates the entire response as strict JSON. Supports the `type` keyword, object `properties`, `required` and boolean `additionalProperties`, and array `items`. Subschemas use the same keywords. |
| `forbidden_tools` | Disjoint list of forbidden launcher names, evaluated against observed command events. |

The optional `budget` mapping in `config/qa-config.yaml` accepts positive integers. Defaults are `version_seconds: 10`, `preflight_seconds: 60`, `model_seconds: 180`, `batch_seconds: 1800`, `cleanup_seconds: 15`, `max_cases: 20`, and `max_launches: 40`. The model subprocess uses the smallest of its case timeout, stage limit, and time remaining before the batch's cleanup reserve. Preflight probes use their remaining stage time. The reserve leaves time for process termination and evidence writes. Filesystem operations and OS teardown can extend elapsed time. Cases and retries that cannot start receive a `BUDGET_EXHAUSTED` record and retain links to earlier attempts. Batch reports include the first unsuccessful run ID, recovery status, and observed token usage. Cost is `NOT_OBSERVABLE`.

See the [STEP 6.5 verification report](reports/step6-5-deterministic-validation.md).

## STEP 6.6 independent semantic evaluation

```powershell
python -B run_qa.py --target prompt-coach --mode evaluate --plan approved-plan.json --plan-id <approved-plan-id> --batch-id <batch-id> --judge-model <approved-model-id>
```

Evaluation reads the original frozen plan, dataset, source excerpts and saved artifacts from a batch executed with that plan. It checks the batch plan reference, case hashes and indexed evidence for each attempt before sending eligible semantic criteria to the judge. The rubric contract and evaluator prompt have version 1, with a frozen rubric hash per case and a prompt hash per evaluation. The OpenAI adapter needs `OPENAI_API_KEY` and submits each request to the Responses API in a fresh context with storage disabled and an empty tool list. The evaluator instructions and the serialized source excerpt, case input and Plugin response occupy separate request fields. Use an approved model and credentials when the evidence can be sent to that service. [Responses API reference](https://developers.openai.com/api/reference/resources/responses/methods/create)

For local controlled validation, replace `--judge-model <approved-model-id>` with `--judge-fixture <file.json>`. The JSON object maps run IDs to evaluator results with a `judgments` array. Each row includes `assertion_id`, `verdict`, `rationale` and `quotes`. The report labels these results as fixture observations. For model requests, it records the requested and observed model IDs separately.

The evaluation requires an exact, uniquely locatable response quote for each conclusive criterion. It records the matched byte ranges and their evidence hashes, along with the frozen source reference. Missing rubrics, unverifiable source excerpts and unsupported citations produce `INCONCLUSIVE`. Attempts without observable valid responses remain `NOT_OBSERVABLE`. Every original runtime verdict and expectation stays in its original record.

Each evaluation creates `artifacts/metadata/evaluation-<id>/` with a start record, `evaluation.json` and `report.md`. Pass `--previous-evaluation <evaluation-id>` with the same batch and plan to retry from saved evidence or obtain a separate judgment. The new record links the earlier one and checks the evidence fingerprint. Conflicting conclusive judgments within that chain leave the criterion `INCONCLUSIVE`. Judge errors return 2 and preserve available results. A handled interruption returns 130. A completed report returns 0 regardless of the recorded semantic verdicts. A hard stop can leave only the start record. See the [STEP 6.6 verification report](reports/step6-6-semantic-evaluation.md).
