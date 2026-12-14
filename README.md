# Plugin QA Agent

The Python orchestrator runs a target's JSONL cases sequentially through Codex CLI. Each attempt uses a disposable runtime workspace and produces a separate evidence record. Runtime QA uses structured evidence and deterministic response assertions. ChatGPT Host QA remains a separate verification effort.

The [0.1.0 release verification](release/verification-0.1.0.md) records the current release decision, live runtime results, supported configuration, and open gaps.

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

## STEP 7.1 rule-based evaluation

Add rules under a JSONL case's `expected.rules`. The original expectation fields and `required_tools` also compile into rules. Rule IDs must be unique within a case. Use the original case and dataset when replaying a run. The evaluator checks the recorded input and expectation digests, the run profile, and the case and attempt identities.

```json
[
  {"rule_id": "ordered-headings", "kind": "response_sections", "expected": ["Summary", "Details"]},
  {"rule_id": "contains-reference", "kind": "response_contains", "expected": "Reference"},
  {"rule_id": "no-placeholder", "kind": "response_excludes", "expected": "TODO"},
  {"rule_id": "preflight-record", "kind": "required_evidence", "expected": "preflight"}
]
```

| Kind | Expected value |
|---|---|
| `response_sections` | Exact ordered Markdown heading titles. Headings inside code fences are ignored. |
| `response_format` | `json` for strict JSON or `single_line` for a single line. |
| `response_schema` | The STEP 6.5 JSON schema subset. |
| `response_contains`, `response_excludes` | A case-sensitive literal substring. |
| `required_tool`, `forbidden_tool` | A normalized launcher name, such as `powershell`. The top-level `required_tools` field also controls preflight. |
| `required_evidence` | An indexed artifact kind, such as `preflight` or `evidence_start`. |

Every evaluation checks runtime completion, Skill discovery and explicit injection, original and workspace integrity, required evidence, and agreement between the saved response and the terminal trace. References contain artifact-root-relative paths, hashes, sizes, and collection metadata. Each rule result records `rule_id`, `status`, `expected`, `actual`, `reason`, and `evidence_refs`. A confirmed Plugin violation is `FAIL`. Runtime prerequisites and known host failures can produce `BLOCKED`. Missing or partial evidence produces `INCONCLUSIVE` when the run has no higher-priority failure. Invalid references and integrity failures produce `ERROR`. The report preserves the category for each affected rule.

Smoke and approved-plan batches use the rule verdict for cases with `expected.rules` and write `rule_evaluation` and `step6_verdict` per attempt in `batch.json`. To replay an existing run offline, including a legacy STEP 6 case, use the following command. `--artifact-root` is optional and accepts a project-relative directory for archived evidence.

```powershell
python -B run_qa.py --mode rules --target prompt-coach --run-id <run-id> --test-id <case-id> --dataset datasets/prompt-coach/step5-runtime.jsonl
```

Replay writes `artifacts/metadata/rules-<id>/evaluation.json`. It returns `0` for `PASS`, `2` for `ERROR` or invalid arguments, and `1` for the other verdicts.

## STEP 7.2 independent LLM judge

```powershell
python -B run_qa.py --target prompt-coach --mode evaluate --plan approved-plan.json --plan-id <approved-plan-id> --batch-id <batch-id> --judge-model <approved-model-id>
```

The judge reads the frozen case and verified evidence for each completed Codex Runtime QA attempt. It evaluates user intent, Plugin instruction compliance, semantic accuracy, appropriateness and completeness, unnecessary execution or answer generation, and unnecessary explanation or repetition. It also evaluates each frozen semantic assertion using its bound expectation and rubric. The exact criteria and output schema are in [judge_rubric.py](runners/judge_rubric.py).

Set `CODEX_API_KEY` and select an approved model with Structured Outputs support. Each request uses a fresh Responses API context with an empty tool list and storage disabled. The request sends the test input, bound expectations, relevant verified Plugin guidance, saved response and summaries of observed actions in a JSON data field separate from the evaluator instructions. Action summaries carry a local citation ID, event type and available status or launcher name. [Responses API reference](https://developers.openai.com/api/reference/resources/responses/methods/create) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

The output has a `judgments` array with one row per supplied criterion ID. Each row contains `assertion_id`, `verdict` (`PASS`, `FAIL`, or `INCONCLUSIVE`), `rationale`, `quotes`, and `execution_evidence_ids`. Conclusive rows require a uniquely locatable response quote or verified execution reference. The engine saves citations as hash-bound byte ranges and marks unsupported judgments `INCONCLUSIVE`.

Each evaluation writes a start record, `evaluation.json` and `report.md` under `artifacts/metadata/evaluation-<id>/`. The JSON includes requested and observed models, request settings, rubric and prompt versions and hashes, schema and input hashes, per-attempt duration and observed token use, and categorized errors. A semantic failure requires a supported failure on a common criterion or a governing case assertion. Mandatory and forbidden case assertions govern when present. The original runtime verdict remains available alongside it. Missing eligible runtime evidence is recorded as `NOT_OBSERVABLE`, and judge failures produce `INCONCLUSIVE` with exit code 2. A handled interruption returns 130. A completed report returns 0 regardless of its semantic verdicts.

Use `--previous-evaluation <evaluation-id>` to retry against the same batch, plan, evidence and judge contract. Conflicting conclusive votes from the same adapter type make that criterion `INCONCLUSIVE`. A new version 2 evaluation starts a fresh chain after a STEP 6.6 evaluation.

For offline verification, replace `--judge-model` with `--judge-fixture <file.json>`, which maps run IDs to version 2 judgment objects. Fixture votes are recorded with fixture provenance. The default suite uses local fixtures and mock HTTP responses. The opt-in live test uses a synthetic injection case and requires `CODEX_API_KEY` and `PLUGIN_QA_LIVE_JUDGE_MODEL` set to an approved model.

```powershell
python -B -m unittest discover -s tests -v
python -B -m unittest discover -s tests -p judge_live.py -v
```

See the [STEP 6.6 verification report](reports/step6-6-semantic-evaluation.md) for the earlier evaluator.

## STEP 7.3 unified evaluation

```powershell
python -B run_qa.py --target prompt-coach --mode unified --plan approved-plan.json --plan-id <approved-plan-id> --batch-id <batch-id> --judge-model <approved-model-id>
```

Unified evaluation reads an approved-plan batch and replays STEP 7.1 against its indexed evidence. The runtime gate verifies attempt identity, successful child and trace completion, Skill discovery and injection, source and workspace integrity, evidence completeness, and the saved final response. STEP 7.2 runs only after those gates pass. A verified deterministic violation can still be evaluated semantically to record both observations.

Runtime gates, common semantic quality criteria and `must` or `forbidden` semantic assertions are required. A `should` semantic assertion or an `optional_tools` check is advisory. Dataset rules are required by default and accept `"required": false` for advisory checks. Legacy expectation fields are required unless all their deterministic bindings are `should`. Required assertions that lack an automated observation are unresolved. Advisory results stay in the report and do not change the final verdict.

The following transitions apply in order for each attempt.

| Condition | Final verdict |
| --- | --- |
| Runtime evidence conflicts, integrity fails, or the child fails without a known blocker | `ERROR` in the runtime domain |
| Frozen case is confirmed skipped | `SKIPPED` |
| Runtime prerequisite, Skill injection, or known host condition blocks evaluation | `BLOCKED` in the runtime domain |
| Runtime validity or completion remains unconfirmed | `INCONCLUSIVE` in the runtime domain |
| Valid runtime and a confirmed failure on any required rule or semantic criterion | `FAIL` in the Plugin domain |
| Valid runtime and invalid evidence for an additional required check | `ERROR` in the runtime domain |
| Valid runtime and a required check blocked by the host | `BLOCKED` in the runtime domain |
| A required observation is unresolved, the judge is unavailable, or conclusive judge votes disagree on a required item | `INCONCLUSIVE` |
| All applicable required checks pass | `PASS` |

The report records supporting checks, their domains, and disagreements. An LLM `PASS` cannot clear a deterministic `FAIL`. Judge errors can coexist with an independently established Plugin failure. A case uses its last runtime attempt for aggregation and retains the earlier attempts. The batch counts final case verdicts. Its verdict uses `ERROR` → `FAIL` → `BLOCKED` → `INCONCLUSIVE` → `PASS` in priority order, with `SKIPPED` for an all-skipped batch. The CLI returns 0 for a passing or all-skipped batch, 1 for other completed decisions, 2 for evaluation or evidence errors, and 130 for interruption.

### STEP 8.1 Failure analysis

```powershell
python run_qa.py --target prompt-coach --mode analyze --evaluation-id <evaluation-id> --plan <frozen-plan.json> --plan-id <plan-id>
```

Use an evaluation produced by `--mode unified` with its original frozen plan. Analysis replays deterministic observations from the stored STEP 6 evidence and revalidates citations on semantic failures. It writes `artifacts/metadata/analysis-<id>/failure-analysis.json` and returns 0 for a completed analysis or 2 for invalid inputs or a session-level interruption. Each attempt records findings with certainty, evidence references, applicable requirements and source line ranges, and repair eligibility. A confirmed behavior violation can have an undetermined source cause.

Automatic selection requires a corroborated Plugin file defect on the final attempt. The current detector recognizes a frozen requirement linking to a missing relative Markdown document when the staged file inventory and an observed, failed `cat` read corroborate the same path. Runtime and judge errors, integrity violations, conflicting criteria and unresolved evidence exclude the attempt from selection. The report records candidate files and locations. Analysis reads the Plugin and preserved evidence and writes only the new report.

Each evaluation creates a new `artifacts/metadata/evaluation-<id>/` directory with a start record, `evaluation.json` and `report.md`. Attempt records carry `run_id`, `attempt_id` (the existing per-attempt run UUID), the index's one-based `attempt_number` and a hash-bound evidence index reference. Re-run the command with the same batch and plan to re-evaluate saved evidence without relaunching the Plugin. Use `--previous-evaluation <evaluation-id>` to link the previous evaluation, compare independent judge votes, and verify that the evidence and judge input still match. Use `--judge-fixture` in place of `--judge-model` for offline verification.

```powershell
python -B -m unittest discover -s tests -p test_semantic.py -v
```

### STEP 8.2 Candidate repair

Use the original frozen plan and the analysis ID produced by STEP 8.1. Set `CODEX_API_KEY` and select a Structured Outputs model approved for the Plugin source.

```powershell
python -B run_qa.py --target prompt-coach --mode repair --analysis-id <analysis-id> --plan <frozen-plan.json> --plan-id <plan-id> --repair-model <model-id>
```

The engine replays the analysis, verifies the registered release and source hashes, and derives an allowlist from confirmed missing Markdown references. The model receives the relevant Skill guidance and the missing reference location and returns Markdown or requests review. It has no tools, case inputs, fixed expectations or judge criteria. The engine copies the verified release into a private staging directory and adds only the allowlisted files. It checks the complete candidate manifest and revalidates the source and evidence before moving the candidate into `workspace/candidates/repair-<id>/`.

Each attempt has a unique ID and local candidate version based on the registered version. The release manifests retain their registered version. The CLI prints `artifacts/metadata/repair-<id>/repair.json`. That directory retains the plan, model receipts, and, once staging has been verified, the file hashes and `changes.diff`. Before committing the workspace, the engine records `repair-prepared.json` with the expected candidate path and hash. A successful run records `APPLIED` and exits 0. Rejected runs exit 2 and retain their available evidence. An interrupted run returns 130. Candidate runtime QA requires a separate run, and this command performs no publishing.

```powershell
# Model request contract. The live test requires CODEX_API_KEY and PLUGIN_QA_LIVE_REPAIR_MODEL.
python -B -m unittest discover -s tests -p test_repair_model.py -v
# Real local file changes with a deterministic model proposal and preserved fixture execution evidence.
python -B -m unittest discover -s tests -p test_semantic.py -k compound -v
```

### STEP 8.3 Regression testing

Use the `repair_id` from an `APPLIED` STEP 8.2 receipt, the original frozen plan, and an approved live STEP 7 judge model. Set `CODEX_API_KEY` to a credential authorized for both the Codex Runtime and the judge model on the Responses API. Enable runtime telemetry to verify explicit Skill injection and observe the runtime model.

```powershell
$env:PLUGIN_QA_CAPTURE_TELEMETRY = '1'
python -B run_qa.py --target prompt-coach --mode regression --repair-id $repairId --plan $frozenPlan --plan-id $approvedPlanId --judge-model $approvedJudgeModel
```

The engine validates the candidate manifest and repair evidence, then runs every case in the approved plan against both versions. This covers historical failures and passes, including related functionality and boundary cases defined in the plan. A derived candidate execution plan binds the candidate bytes and version while retaining the frozen dataset, input and expectation hashes, and evaluation criteria. The runner stages the Skill in an isolated workspace, and STEP 7 checks observed injection, integrity, responses and rubric verdicts.

The engine runs two paired rounds, reversing version order in the second round. STEP 7 independently judges each eligible response twice. Disagreement on the same response is reported separately from variation across fresh runs. The engine confirms a regression when the same check goes from PASS to FAIL in both rounds with agreement on each response and compatible observed runtime and judge profiles. Every frozen case is required. A candidate receives `VERIFIED` only when every case passes with a stable comparison and the final integrity checks pass. A required failure or blocker in either round prevents verification.

The CLI prints `artifacts/metadata/regression-<id>/regression.json`, which records the candidate version, source changes, historical verdicts, paired results, and references to full runtime and STEP 7 artifacts. Each run preserves its own report and progress records. Exit codes are `0` for `VERIFIED`, `1` for `NOT_VERIFIED`, `2` for an input or evidence error, and `130` for an interruption. Verification is recorded locally in the regression report.

### STEP 8.4 Auto Repair Loop

Use an approved frozen plan, `CODEX_API_KEY`, and Runtime telemetry. The repair and judge model IDs must be approved for the supplied Plugin guidance and evaluation data.

```powershell
$env:PLUGIN_QA_CAPTURE_TELEMETRY = '1'
python -B run_qa.py --target prompt-coach --mode auto-repair --plan $frozenPlan --plan-id $approvedPlanId --repair-model $approvedRepairModel --judge-model $approvedJudgeModel --max-seconds 1800 --max-tokens 300000
```

The loop runs the original plan and analyzes the observed failure. The initial repair policy adds missing Markdown references supported by frozen source lines and verified Runtime evidence. A frozen `required_reference` rule can check that a Skill-relative Markdown path exists in the verified staged Skill manifest. Each candidate is built from its verified parent and compared against fresh parent runs using the STEP 8.3 paired regression policy. The loop can attempt at most three repairs. Runtime retries follow the frozen case policy and are counted separately.

The default shared budget is 1,800 seconds and 300,000 observed tokens across Runtime, repair, and judge calls. With `--max-cost-microusd`, the loop holds before a call whose price cannot be established. Strict spending mode also requires a pre-call token bound. The loop preserves observed usage and records the budget stage when it stops. Process cleanup and evidence writes can finish after the work deadline.

The CLI prints `artifacts/metadata/auto-repair-<id>/auto-repair.json`. Iteration receipts link the analysis, parent and candidate versions, patch, batch evidence, judgments, and regression outcome. A verified candidate is recorded as `PENDING_APPROVAL` in the local receipt. Exit code `0` indicates a candidate awaiting approval or an original baseline that already passed. Exit code `1` indicates a held loop and `130` indicates interruption.

## STEP 9.1 End-to-end QA

Start from a local release snapshot registered by the target configuration. Run the full Codex Runtime pipeline with an approved plan, or supply an approved requirement and case spec to freeze the selected JSONL in the same command.

```powershell
python -B run_qa.py --target prompt-coach --mode pipeline --plan approved-plan.json --plan-id <plan-id> --judge-model <judge-model> --repair-model <repair-model>
python -B run_qa.py --target prompt-coach --mode pipeline --plan-spec approved-spec.json --dataset datasets/prompt-coach/step5-runtime.jsonl --judge-model <judge-model> --no-repair
```

| Option | Required input | Execution |
| --- | --- | --- |
| `--no-repair` | Approved plan or spec and Judge model | Runs the baseline and analyzes failures. Candidate creation and regression stay disabled. |
| `--evaluate-only` | Frozen plan, plan ID, `--batch-id`, Judge model | Replays saved Runtime evidence and runs unified evaluation. Uses `CODEX_API_KEY` for the Judge. |
| `--regression-only` | Frozen baseline plan, plan ID, candidate, Judge model | Runs paired regression on an applied repair or a manifest-pinned local candidate. Uses `CODEX_API_KEY`. |
| `--resume-pipeline <pipeline-id>` | Target ID and the ID printed when the run started | Uses saved options, checkpointed cases and completed model receipts. An approval can be supplied on resume when the pipeline is waiting for its first approved plan. |

Full QA uses the existing dedicated Runtime configuration and `CODEX_API_KEY` for its Judge and repair worker. The plan, dataset, Runtime settings and evaluation policy must match their checkpoints on resume. For a draft-first run, use `--fixture-response` with the STEP 6.3 adapter and optionally `--skill` and `--regression-dataset`. The pipeline saves the validated draft and returns `AWAITING_APPROVAL`. Review the draft and resume with an approved spec and dataset or an approved plan and ID. The [plan contract](docs/step6-1-contract.md) defines those inputs.

For a local candidate, supply `--candidate-path` under the configured `workspace_root/candidates`, its file manifest SHA-256 with `--candidate-sha256`, and one or more frozen IDs with `--priority-case`. The pipeline binds the candidate and builds a separate execution plan using the approved cases and expectations. When the approved plan uses a different CLI version from the project default, set `--approved-cli-version` to the approved value. Use `--windows-profile mxc` to bind read-only MXC execution plans and require matching preflight evidence.

Resume the same pipeline with `--regression-stage plan` for a call-free slot inventory or `--regression-stage runtime-probe` for one Runtime attempt on the first priority case. After the Runtime probe completes and Judge service is available, use `--regression-stage priority` to evaluate the priority cases. After those cases pass both judgments, `--regression-stage full` continues the paired rounds. `--preserved-regression` imports compatible evidence.

After Judge service recovers, `--retry-rejected-judge` allows a second attempt for a slot with a confirmed HTTP 429. If that attempt also received a confirmed 429, use `--retry-rejected-judge=3` to allow a third attempt. The argument is a total per-slot limit from 2 to 10. Previous receipts are retained, completed slots are reused, and requests with unconfirmed outcomes remain subject to the existing recovery checks.

When resuming a v3 regression with preserved baseline Runtime evidence, supply `--reuse-baseline-judges-from <pipeline-id>` to reuse matching Judge receipts from another v3 regression. The source is saved with the new pipeline. Each reused vote must match the round, Runtime ID, vote number, model, instructions, and input, and must have a completed receipt.

| Stage | Handoff and failure behavior |
| --- | --- |
| Source registration | Verifies the local package and source metadata against the release manifest. Invalid snapshots stop before Runtime. |
| Requirements and plan | Validates approved source references, case bindings and required coverage. Saves the approved dataset, case and configuration fingerprints. |
| Runtime and evidence | Checks the environment before launching cases. Uses the existing disposable Runtime workspace. The batch links preflight results, attempts, traces and responses, including partial evidence. |
| Evaluation and analysis | Combines deterministic rules and the Judge using the frozen plan. On a failed or blocked baseline, replays available evidence to identify causes and eligible changes. |
| Candidate and regression | A confirmed repair target can produce one isolated candidate per pipeline run. The existing paired regression policy uses the frozen cases and expectations. A verified candidate ends at `PENDING_APPROVAL`. Source and release files stay protected and publication remains a separate action. |

Each invocation updates `pipeline.json` and `report.md` under `artifacts/metadata/pipeline-<id>/`. The reports link the completed stage receipts and available partial results. Resuming revalidates the linked inputs and leaves completed cases and evaluations in place. Preflight runs again when cases remain to be launched. If a prior child exit or provider request outcome is unconfirmed, the pipeline records `BLOCKED` and preserves the reservation so a resume cannot launch a duplicate.

A versioned regression pipeline can replay a priority Judge recovery bound by its local `judge-recovery.json` checkpoint. It verifies both independent completed receipts against the original request, frozen rubric and preserved Runtime response. Run the call-free `plan` stage to verify the recovered votes and record the priority gate before resuming `full`.

For the next Prompt Coach regression, see the [STEP 9.10 runbook](docs/step9-10-regression-runbook.md). It uses an explicit execution contract to bind revised Judge guidance and verified section observations to the unchanged frozen plan.

When the compound semantic fixture, its setup, the scheduled unified budget test, or the Runtime hard-stop test fails, unittest prints a diagnostic path under `artifacts/metadata/local-test-failures/`. The bundle contains redacted fixture artifacts and subprocess diagnostics captured before the fixture artifact directory is removed.

Exit codes are `0` for pass, skipped-only evaluation or verified candidate awaiting approval, `1` for an unmet QA outcome or pending input, `2` for an input, execution or evidence error, and `130` for an interrupted run. The STEP 9.1 reports cover Codex Runtime QA. ChatGPT Host QA is separate.

## Scheduled QA and recovery

Freeze and approve the plan using the [STEP 6.1 contract](docs/step6-1-contract.md). Register the schedule once with the plan ID, an explicit UTC offset, an interval, and an approved Judge model. Set `CODEX_API_KEY` for scheduled Judge calls. Omit `--judge-model` to run Runtime QA and its deterministic checks only. Use the same QA account, project checkout, configuration and telemetry settings when registering and running.

```powershell
$start = [DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
python -B run_qa.py --target prompt-coach --mode schedule-register --schedule daily --plan approved-plan.json --plan-id $approvedPlanId --starts-at $start --every-seconds 86400 --judge-model $approvedJudgeModel --spending-mode observed --max-tokens 120000
python -B run_qa.py --target prompt-coach --mode schedule-start --schedule daily
```

`schedule-start` runs in the foreground and can be managed by the host's service supervisor. It checks for the latest due occurrence once a second. On restart, it considers the current occurrence. Earlier missed occurrences can be triggered explicitly. Slot 0 is the first scheduled time, and each following slot adds one interval. Leave out `--slot` on `schedule-run` to trigger the current due slot.

```powershell
python -B run_qa.py --target prompt-coach --mode schedule-run --schedule daily --slot 0
python -B run_qa.py --target prompt-coach --mode resume --schedule daily --slot 0
python -B run_qa.py --target prompt-coach --mode schedule-stop --schedule daily
```

Ctrl+C stops the foreground worker and requests interruption of its active work. `schedule-stop` retires the schedule and lets an active occurrence finish. Use a new schedule name to register a new definition. Explicit `resume` can inspect or continue a previously started occurrence after retirement. A completed occurrence returns its saved result. Concurrent triggers use the same occurrence ID and the job's OS lock. Keep the checkout's `artifacts/schedules` control directory and the configured evidence root together across restarts. Use one shared checkout for each QA schedule.

Each occurrence keeps its own batch ID, attempt records and report revisions. The CLI prints the result path. `job-result.json` and `job-report.md` link the Runtime report, any unified evaluation, and the previous revision. The completed Runtime projection is also available at `<artifact_root>/metadata/<batch-id>/batch.json` for evaluation replay. Runtime journals link attempts using `first_run_id` and `previous_run_id`. An interrupted report may contain a prefix of the cases. Completed cases and completed Judge receipts are reused after the plan, dataset, inputs, expectations, Runtime configuration and Judge settings are verified.

The process exit checkpoint and a terminal Runtime turn establish separate facts. A timeout with confirmed termination and a terminal turn can still qualify under the frozen case's retry policy. A timeout without a terminal turn leaves model completion unconfirmed. Similarly, a local Judge timeout confirms only the local worker stop when the OS provides exit evidence. The occurrence remains `BLOCKED` while either local termination or the remote outcome is unresolved. Review the linked reservation, process-exit and attempt evidence. Active scheduled Runtime attempts checkpoint up to 128 KiB per stream through the last complete line as redacted `partial-*.log` files. Normal completion and handled interruptions also preserve the standard attempt evidence.

### Time, token and cost limits

The existing `budget.batch_seconds`, `cleanup_seconds`, `preflight_seconds` and `model_seconds` settings apply to a scheduled occurrence. For example, the following Runtime configuration reserves the last 15 seconds for cleanup. Freeze the plan after setting these values.

```yaml
budget:
  batch_seconds: 900
  cleanup_seconds: 15
  preflight_seconds: 60
  model_seconds: 120
```

The time window starts when an occurrence first runs and includes downtime, preflight, Runtime and Judge work. The local Runtime and Judge worker use the remaining work deadline. Cleanup and evidence writes can extend past that deadline. Provider-side cancellation requires separate confirmation.

Token and USD limits are shared across Runtime attempts and independent Judge calls. `--max-cost-microusd 250000` is US$0.25. `--spending-mode strict` is the default. With a token or cost limit, it requires a provider-enforced upper bound for the entire upcoming call. The current integrations return `BLOCKED` for that configuration. In `observed` mode, a token limit blocks subsequent calls at the limit, after an overage, or when a prior call's total usage is unavailable. A single admitted call can exceed the remaining observed token allowance. A configured cost limit blocks when pricing or cost usage cannot be verified. Without a configured token or cost limit, available usage is still recorded and missing values remain `NOT_OBSERVABLE`. Reports show the observed totals, unknown calls, exhausted dimensions and any overage. The budget and unresolved reservations persist across retries and resumes.

The [STEP 10 follow-up verification](release/verification-0.1.0-step10.md) records production Runtime evidence, local process tests and the independent Judge verification status.
