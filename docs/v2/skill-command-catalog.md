# Plugin QA V2 · Skill 및 Command 카탈로그

상태 `설계 초안`, Registry 버전 `1`. 공통 ID와 계약은 후속 구현이 참조할 명세다. 현재 실행 가능한 프로젝트 진입점은 [호스트 연결](#host-bindings)에 표시했다. 실행 인스턴스, 참조 형식, 증적 및 상태 규칙은 [Task Contract](task-contract.md)가 정의한다.

<a id="command-registry"></a>

## Command Registry

명령이 지정됐으면 정확한 ID로 찾는다. 자연어 요청은 목표 산출물과 변경 권한을 기준으로 후보를 고른다. 보존 증거만 검토하는 요청은 `qa.evidence.rules`, `qa.evidence.import`, `qa.outcome.combine`, `qa.failure.analyze` 중 해당 항목으로 연결한다. 이전 실행을 잇는 요청은 `qa.workflow.resume`으로 연결하며, 새 실행을 만드는 조건과 구분한다. 여러 단계가 요청된 경우 `qa.workflow.run`의 허용 범위 안에서 묶는다. ID와 버전 조합이 등록되지 않았으면 `COMMAND_UNSUPPORTED`를 반환한다.

| ID | 선택 기준 | 필요 Skill | 직접 읽을 명세 |
| --- | --- | --- | --- |
| `qa.target.register` | 로컬 릴리스 또는 Skill 목록 등록 | 없음 | [등록](#qa-target-register) |
| `qa.plan.draft` | 요구사항·테스트 초안 만들기 | `qa-plan-authoring` | [초안](#qa-plan-draft) |
| `qa.plan.freeze` | 승인 명세와 데이터셋 동결 | 없음 | [동결](#qa-plan-freeze) |
| `qa.runtime.run` | 실제 대상 Runtime 실행·증거 확보 | 없음 | [Runtime](#qa-runtime-run) |
| `qa.evidence.rules` | 실행 증거로 규칙 재생 | 없음 | [규칙 재생](#qa-evidence-rules) |
| `qa.judge.evaluate` | 승인 기준으로 독립 의미 평가 | `qa-independent-judge` | [Judge](#qa-judge-evaluate) |
| `qa.outcome.combine` | Runtime·규칙·의미 결과 통합 | 없음 | [통합 판정](#qa-outcome-combine) |
| `qa.failure.analyze` | 실패 원인과 수리 가능 범위 귀속 | 없음 | [실패 분석](#qa-failure-analyze) |
| `qa.repair.propose` | 근거가 확인된 최소 수정안 생성 | `qa-repair-proposal` | [수리 제안](#qa-repair-propose) |
| `qa.repair.apply` | 검증된 수정안을 격리 후보에 적용 | 없음 | [후보 적용](#qa-repair-apply) |
| `qa.evidence.import` | 호환 가능한 보존 증거 재사용 | 없음 | [가져오기](#qa-evidence-import) |
| `qa.regression.verify` | 원본·후보 계획/프로브/우선/전체 회귀 | 하위 Judge Task에만 적용 | [회귀](#qa-regression-verify) |
| `qa.workflow.run` | 새 Pipeline, 보존 배치 평가 또는 자동수리 시작 | 하위 Task에만 적용 | [워크플로](#qa-workflow-run) |
| `qa.workflow.resume` | 기존 Pipeline 또는 일정 회차 이어서 실행 | 하위 Task에만 적용 | [재개](#qa-workflow-resume) |
| `qa.schedule.manage` | 등록·작업자 시작·회차 실행·중지 | 하위 Task에만 적용 | [일정](#qa-schedule-manage) |

Registry 항목의 키는 `command_id`, `command_revision`(이 문서의 모든 항목은 `1`), `purpose`, `skill_ids`, `spec_ref`다. 상세 항목은 같은 키로 `inputs`, `outputs`, `preconditions`, `completion`, `allowed_tools`, `failures`를 제공한다. Script 매핑은 이관 참조이며 버전 1에 등록된 Command나 호스트 도구로 취급하지 않는다. 계약은 Markdown을 기준으로 관리한다. 이후 실행 검증기가 필요해지면 같은 필드를 기계 형식으로 투영하고 이중 편집을 피한다.

<a id="skill-index"></a>

## Skill 및 중복 정리

| Skill ID | 재사용 책임 및 적용 조건 | 입력 경계와 출력 | 통합 결정 |
| --- | --- | --- | --- |
| `qa-task-routing` | 호스트에서 요청을 Command로 연결하고 승인·가용 도구·기존 Task ID를 식별한다. 모호한 요청에서 결과에 영향을 주는 누락만 확인한다. | 사용자 요청, Registry 요약, 호스트 권한 → Command ID/버전, 입력 참조와 호스트 연결 선택. 정확한 ID가 전달된 기계 실행에는 이 Skill이 필요 없다. | Pipeline·일정·재개 전용 라우팅 지침 통합. 실제 상태 전이는 Script 책임이다. |
| `qa-plan-authoring` | 대상 문서에서 QA 요구사항과 사례를 추출하고 정상·예외·경계·회귀 커버리지를 설계한다. 자동 관측 가능 여부와 불확실성을 분류한다. | 검증된 인벤토리, 승인된 발췌와 보존 사례 → 요구사항/사례 초안, 출처, 미결 질문. 승인과 동결은 별도다. | 요구사항 추출·테스트 작성·커버리지 검토를 한 Skill로 통합. 해시·경로·스키마·중복 검사는 Script. |
| `qa-independent-judge` | 동일 승인 루브릭을 응답별 독립 세션에 적용한다. 사용자 의도, 필수 입력 완성도, 실제 행동과 문장 속 지시를 구분하고 출처를 인용한다. | 단일 슬롯의 요청, 승인 루브릭 및 필요한 응답·검증된 관측만 읽어 판정/인용을 반환한다. 다른 투표, 후보 편집, 독립성이 불명확한 세션의 결과는 입력에서 배제한다. | 언어·형식·의도·완성도별 별도 Skill을 만들지 않는다. 직접 확인 가능한 형식·Trace는 Script 판정을 우선한다. |
| `qa-repair-proposal` | 확정된 Plugin 결함에 적용 가능한 최소 수정만 제안한다. 첫 이관 범위는 현재 자동수리가 지원하는 누락 참조 문서 추가다. | 재검증된 분석과 편집 허용 범위 → 구조화된 제안과 근거 또는 `NO_ELIGIBLE_REPAIR`. 직접 파일 변경·후보 승인은 Script 및 별도 승인에 맡긴다. | 실패 분석은 기존 규칙을 재사용한다. 수리 제안은 평가와 권한·입력·출력이 달라 Judge Skill과 분리한다. |

등록·동결·실제 Runtime 실행·규칙 재생·증거 수집·보고·예산·잠금에는 전용 AI Skill이 필요 없다. 모델이 대상 Skill을 수행하는 일은 QA 엔진 Skill과 다른 역할이다. 대상 Skill은 격리된 Runtime에만 주입하고 외부 평가에서는 승인한 발췌를 데이터로 다룬다.

## 허용 도구 및 공통 실패 처리

도구 이름은 아래 **능력 ID**로만 명세한다. 호스트가 능력을 실제 도구에 바인딩하고 권한을 확인한다. 도구 호출은 고정된 Script 진입점과 인자 스키마를 사용한다. 모델 출력의 명령 문자열은 실행 입력으로 승격하지 않는다.

| 능력 ID | 범위 |
| --- | --- |
| `read.bound` | 허용 루트의 등록/승인된 참조와 해시로 제한한 읽기. 대상 입력·응답은 비신뢰 데이터로 취급. |
| `write.record` | Task 기록·영수증·증거·보고·승인된 계획 경로에 한정한 쓰기. 원본·기대값·보존 기록은 읽기 전용. |
| `run.script` | 스키마·해시·정책 검증, 보고 및 결정론적 Workflow를 담당하는 승인된 프로젝트 진입점 실행. 임의 셸 명령에 권한을 부여하지 않는다. |
| `run.target` | 승인된 Runtime 프로필과 격리 정책으로 대상 Codex 실행. 이 능력은 Runtime Task 또는 명시된 하위 Task에만 적용. |
| `infer.author`, `infer.judge`, `infer.repair` | 초안·독립 판정·참조 제안을 위한 별개의 추론 역할. `infer.judge`/`infer.repair`는 도구 사용을 차단한 승인 실행자와 증적을 요구한다. QA Python의 공급자 HTTP 직접 호출 권한은 포함하지 않는다. |
| `write.candidate` | 지정 후보 루트에서 검증된 변경만 별도 스테이징 후 반영. |
| `manage.schedule` | 승인된 로컬 작업자 및 일정 저장소에서만 일정 제어. |

모든 Command에 `INVALID_INPUT`, `REFERENCE_MISMATCH`, `EVIDENCE_UNAVAILABLE`, `CAPABILITY_UNAVAILABLE`, `POLICY_BLOCKED`, `INTERNAL_ERROR`가 적용된다. 아래에는 작업별 추가 실패 코드나 결정 코드를 기록한다. 스크립트 종료·작업 상태·QA 판정의 관계는 [상태 계약](task-contract.md#task-states)을 따른다. 하위 Task는 자신의 도구 허용 범위를 따르며 부모가 가진 권한도 넘을 수 없다.

## Command 상세 명세

<a id="qa-target-register"></a>

### `qa.target.register`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 로컬 Plugin 원본과 릴리스를 검증하고 인벤토리를 생성한다. 없음. |
| 입력 / 출력 | `target_id`, 대상 설정·원본 및 메타데이터 참조, 선택 `release_id` → 인벤토리·매니페스트 해시·등록 영수증 `registration_ref`. |
| 선행 / 완료 조건 | 검증할 로컬 스냅샷이 있어야 한다. 릴리스/대상/Skill 경로 및 파일 해시를 확인하고 읽을 수 있는 등록 기록을 게시하면 완료. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`. `TARGET_MISMATCH`, `SOURCE_CHANGED`, `UNSAFE_PATH`. |
| Script 재사용 | [registration.py](../../runners/registration.py), [integrity.py](../../runners/integrity.py). |

<a id="qa-plan-draft"></a>

### `qa.plan.draft`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 검증된 요구사항 출처로 테스트 초안을 만들고 커버리지와 미결 항목을 표시한다. `qa-plan-authoring`. |
| 입력 / 출력 | `registration_ref`, `skill_id`, 승인된 발췌, 보존 회귀 사례 참조, 선택 `proposal_ref` → 요구사항/케이스 초안, 커버리지, 승인 요청용 `draft_ref`. |
| 선행 / 완료 조건 | 등록과 출처 해시가 일치해야 한다. 제안 또는 승인된 로컬 입력을 스키마·출처·회귀 중복/보호 검증 후 기록하면 완료. 커버리지 공백은 결과에 남기며, 승인된 명세가 되려면 별도 승인 필요. |
| 허용 도구 / 실패 유형 | `read.bound`, `infer.author`, `run.script`, `write.record`. `PROPOSAL_INVALID`, `BROKEN_SOURCE`, `REGRESSION_CONFLICT`. |
| Script 재사용 | [drafting.py](../../runners/drafting.py). 현재 프로젝트 CLI는 로컬 JSON 공급 경로를 제공한다. |

<a id="qa-plan-freeze"></a>

### `qa.plan.freeze`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 승인된 명세·케이스·루브릭·Runtime 제약을 동결한다. 없음. |
| 입력 / 출력 | `registration_ref`, `approved_spec_ref`, `dataset_ref`, 승인 참조, 유효 Runtime 설정, 새 출력 경로 → `PlanRef`(계획 ID·경로·원시 SHA-256)와 검증 기록. |
| 선행 / 완료 조건 | 승인 명세·입력·기대값 출처를 검증할 수 있어야 한다. 대상을 재확인하고 `PlanRef`를 다시 읽어 해시 확인을 마치면 완료. 실행 시 사용할 승인 계획 ID는 독립 승인 기록과 대조한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`. `APPROVAL_REQUIRED`, `PLAN_CHANGED`, `DATASET_CHANGED`, `EXPECTATIONS_CHANGED`, `OUTPUT_EXISTS`. |
| Script 재사용 | [contracts.py](../../runners/contracts.py), [freeze_plan](../../run_qa.py#L321), [STEP 6.1](../step6-1-contract.md). |

<a id="qa-runtime-run"></a>

### `qa.runtime.run`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 실제 Codex Runtime에서 승인 사례를 실행하고 관측 증거를 수집한다. QA Skill 없음. |
| 입력 / 출력 | 승인 계획 참조와 ID, 사례 선택, Runtime/OS 프로필, 제한 예산, 선택 승인된 후보 매니페스트 참조 → 배치·시도 ID, 응답·Trace·종료·무결성 및 `batch_ref`. |
| 선행 / 완료 조건 | 계획·원본/후보·설정 해시 대조와 사전 점검, 분리된 작업 공간/자격, 실행 예약이 필요하다. 요청 사례별 시도·종결 또는 미실행 사유가 증거로 남고 배치가 게시되면 전달 완료. 실제 실행 성공은 턴/종료 증거로 별도 판정한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `run.target`, `write.record`. `PLAN_CHANGED`, `PREFLIGHT_BLOCKED`, `INTEGRITY_FAILED`, `BUDGET_EXHAUSTED`, `REQUEST_OUTCOME_UNCONFIRMED`. |
| Script 재사용 | [batch.py](../../runners/batch.py), [codex_runner.py](../../runners/codex_runner.py), [preflight.py](../../runners/preflight.py), [windows_case.py](../../runners/windows_case.py). |

<a id="qa-evidence-rules"></a>

### `qa.evidence.rules`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 보존된 Trace와 응답에서 결정론 규칙을 재생한다. 없음. |
| 입력 / 출력 | `target_id`, 사례 및 기대값 참조 또는 승인 계획, `run_id`, 증거 인덱스 → 규칙별 관측/상태/근거의 `rules_ref`. |
| 선행 / 완료 조건 | 원본 루트와 실행 ID·사례·해시가 일치해야 한다. 각 규칙에 직접 증거나 누락/미확정 사유가 기록되고 보고서를 재조회할 수 있으면 완료. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`. `EVIDENCE_CHANGED`, `ATTEMPT_BINDING_MISMATCH`, `MISSING_OBSERVATION`. |
| Script 재사용 | [rule_evaluation.py](../../runners/rule_evaluation.py), [historical.py](../../runners/historical.py), [section_evidence.py](../../runners/section_evidence.py). |

<a id="qa-judge-evaluate"></a>

### `qa.judge.evaluate`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 승인된 기준으로 특정 응답에 독립 판정 한 표를 생성한다. `qa-independent-judge`. |
| 입력 / 출력 | 승인 계획/실행 계약, 사례 ID·Runtime ID, 논리 투표 슬롯, 검증된 응답·관측, Judge 프로필, 선택 이전 평가 연결 → `judgment_ref`, 인용 검증 결과, 시작/종료 영수증, 관측 모델·사용량. 승인된 완료 영수증의 재사용은 `qa.evidence.import`를 경유한다. |
| 선행 / 완료 조건 | Runtime 게이트를 확인하고 승인된 루브릭과 독립 세션/도구 차단을 바인딩한다. 입력·출력·실행 신원, 엄격한 결과 스키마와 인용의 증거 위치가 확인된 판정을 게시하면 완료. 의미 `FAIL`·`INCONCLUSIVE`도 유효 판정이다. `--judge-fixture`는 검증용 입력으로 보존하고 라이브 표나 후보 승인 증거로 채택하지 않는다. |
| 허용 도구 / 실패 유형 | 제어기는 `read.bound`, `run.script`, `infer.judge`, `write.record`. Judge는 제공된 데이터와 구조화 응답만 사용. `JUDGE_UNAVAILABLE`, `PROFILE_MISMATCH`, `JUDGE_OUTPUT_INVALID`, `REQUEST_OUTCOME_UNCONFIRMED`, `CONFIRMED_REJECTION`. |
| Script 재사용 | [semantic.py](../../runners/semantic.py), [judge_rubric.py](../../runners/judge_rubric.py), [journal.py](../../runners/journal.py). 기존 Responses 호출의 교체는 후속 단계다. |

<a id="qa-outcome-combine"></a>

### `qa.outcome.combine`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 승인된 규칙과 의미 평가를 통합하고 결정적인 근거를 보고한다. 없음. |
| 입력 / 출력 | 승인 계획, 배치/실행 참조, 규칙 결과, Judge 결과 또는 명시된 평가 불가 기록 → 사례별/배치 `evaluation_ref`, 결정 코드·충돌·보고서. |
| 선행 / 완료 조건 | 증거와 계획의 사례·시도가 일치해야 한다. Runtime 게이트, 필수 규칙, 평가 가용성을 기존 정책 순서로 적용하고 미확정 상태와 근거를 모두 기록한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`. `EVIDENCE_CHANGED`, `EVALUATION_INPUT_MISMATCH`, `JUDGE_UNAVAILABLE`(필수 평가 공백을 나타내는 원인). |
| Script 재사용 | [unified.py](../../runners/unified.py), [semantic.py](../../runners/semantic.py). |

<a id="qa-failure-analyze"></a>

### `qa.failure.analyze`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | Plugin·Runtime·평가 기준·증거 문제의 귀속과 자동수리 적격성을 확인한다. 없음. |
| 입력 / 출력 | 승인 계획과 `evaluation_ref`, 연결된 증거 → 발견 사항·확실성·출처·자동수리 적격 항목 `analysis_ref`. |
| 선행 / 완료 조건 | 평가 재생과 증거 대조가 가능해야 한다. 원인과 불확실성을 해당 규칙 및 증거에 연결해 게시하면 완료. 적격 수리 0건도 유효 결과다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`. `ANALYSIS_MISMATCH`, `EVIDENCE_CHANGED`, `INSUFFICIENT_EVIDENCE`. |
| Script 재사용 | [failure_analysis.py](../../runners/failure_analysis.py). |

<a id="qa-repair-propose"></a>

### `qa.repair.propose`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 검증된 결함의 허용 범위에서 최소 수정안을 작성한다. `qa-repair-proposal`. |
| 입력 / 출력 | 승인 계획·`analysis_ref`, 부모 매니페스트, 허용 경로/편집 종류, 제안 실행자 프로필과 예산 → `proposal_ref`, 변경 내용 해시·근거·실행 영수증 또는 적격 변경 없음 기록. |
| 선행 / 완료 조건 | 분석을 재검증하고, 확정된 결함과 편집 범위를 연결한다. 제안 스키마·경로·내용·비밀 검사 후 후보 적용 전의 자료로 게시하면 완료. 적격 결함이 없으면 호출 0건과 이유를 기록한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `infer.repair`, `write.record`. `NO_ELIGIBLE_REPAIR`(결정 코드), `PROPOSAL_INVALID`, `EVIDENCE_CHANGED`, `REQUEST_OUTCOME_UNCONFIRMED`. |
| Script 재사용 | [candidate_repair.py](../../runners/candidate_repair.py)의 `plan_repairs`, `model_context`, `reference_bytes`. |

<a id="qa-repair-apply"></a>

### `qa.repair.apply`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 검증된 제안을 격리 후보에 스테이징하고 최소 diff를 확정한다. 없음. |
| 입력 / 출력 | `proposal_ref`, `analysis_ref`, 승인 계획, 부모 매니페스트, 후보 변경 권한 범위 → 후보 경로·전후 매니페스트·diff·적용 영수증 `candidate_ref`. |
| 선행 / 완료 조건 | 제안에 유효한 변경이 있고 분석/부모 해시 및 경로 정책이 일치해야 한다. 원본 무결성과 스테이징 결과를 확인한 뒤 후보를 원자적으로 반영하고 `qa_status=NOT_RUN`으로 기록한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.candidate`, `write.record`. `CANDIDATE_EXISTS`, `PARENT_CHANGED`, `CANDIDATE_MANIFEST_MISMATCH`, `UNSAFE_PATH`. |
| Script 재사용 | [candidate_repair.py](../../runners/candidate_repair.py)의 스테이징·매니페스트·일시 중단 복구 로직. |

<a id="qa-evidence-import"></a>

### `qa.evidence.import`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 보존된 Runtime 또는 Judge 증거를 현재 슬롯에서 재사용할 수 있는지 검증한다. 없음. |
| 입력 / 출력 | `kind=runtime` 또는 `judge`, 승인된 아카이브 참조, 대상 계획·실행 계약·슬롯, 현재 예상 해시/프로필 → 검증 결과, 출처 및 `import_ref`. |
| 선행 / 완료 조건 | 아카이브 루트와 스키마를 해석할 수 있어야 한다. Runtime은 계약·사례·프로필·응답·종료 증거, Judge는 요청 해시·시도·모델·완료 영수증·검증된 결과를 대조한다. 각 슬롯을 `REUSED`, `INCOMPATIBLE`, `UNRESOLVED` 중 하나로 기록하면 검토 완료. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`. `EVIDENCE_CHANGED`, `PROFILE_MISMATCH`, `ARCHIVED_JUDGE_OUTCOME_UNCONFIRMED`, `LEGACY_FORMAT_UNSUPPORTED`. |
| Script 재사용 | [slot_import.py](../../runners/slot_import.py), [historical.py](../../runners/historical.py), [execution_contract.py](../../runners/execution_contract.py). |

<a id="qa-regression-verify"></a>

### `qa.regression.verify`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 원본과 후보를 동결 조건에서 비교하고 우선 게이트와 승격 판단을 기록한다. 독립 Judge Skill은 하위 Task에서만 로드한다. |
| 입력 / 출력 | `phase`(`plan`, `runtime-probe`, `priority`, `full`), 승인 계획·실행 계약, 원본과 후보 참조, 우선 사례·예산, 선택 보존 증거와 우선 게이트 참조 → 슬롯 계획/체크포인트 및 단계별 비교/보류·승인 대기 기록. |
| 선행 / 완료 조건 | 후보/계획/프로필을 대조한다. `plan`은 슬롯·호환 증거만 검토하고 호출/신규 시작 예약 0건을 확인한다. `runtime-probe`는 첫 우선 사례의 Runtime 상태와 증거를 기록한다. `priority`는 선정 사례의 증거와 독립 두 표를 검증하고 승인 게이트 또는 보류 사유를 기록한다. 계약이 요구하는 `full`은 호환 우선 게이트를 요구하며, 두 라운드 양측·응답당 두 표와 비교 기준으로 최종 판단을 기록한다. 기존 회귀 계약의 필수 실패·미확정 처리를 보존한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`, 선택된 하위 Runtime/증거/Judge/통합 Task의 허용 도구. `PRIORITY_NOT_VERIFIED`, `REGRESSION_SLOTS_PENDING`, `PROFILE_MISMATCH`, `REGRESSION_NOT_VERIFIED`(QA 결정 코드). |
| Script 재사용 | [regression.py](../../runners/regression.py), [orchestrator.py](../../runners/orchestrator.py), [실행 계약·회귀 절차](../step9-10-regression-runbook.md). |

<a id="qa-workflow-run"></a>

### `qa.workflow.run`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 개별 Command를 묶어 신규 QA Pipeline 또는 자동수리 루프를 실행한다. Skill은 하위 Task에서만 필요. |
| 입력 / 출력 | `mode`(`full`, `evaluate_only`, `auto_repair`), 대상, 승인 계획 또는 초안/명세 참조, 모드별 배치 참조, 수리/예산 정책 → Workflow ID, 하위 Task 참조, 결과·보류 사유·체크포인트. |
| 선행 / 완료 조건 | `evaluate_only`는 바인딩된 보존 배치가 필요하다. `full`은 초안까지 진행할 수 있으며 승인 계획 확보 전 Runtime을 차단한다. `auto_repair`는 승인 계획·적격 실패·후보 범위·예산 검증을 거치며 최대 3회와 중단 조건을 따른다. 승인된 단계들의 결과 및 종료/대기 근거를 체크포인트로 게시한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`, 승인된 하위 Task 능력. `APPROVAL_REQUIRED`, `BUDGET_EXHAUSTED`, `REQUEST_OUTCOME_UNCONFIRMED`, `DEPENDENCY_BLOCKED`. |
| Script 재사용 | [orchestrator.py](../../runners/orchestrator.py), [auto_repair.py](../../runners/auto_repair.py), [budget.py](../../runners/budget.py). |

<a id="qa-workflow-resume"></a>

### `qa.workflow.resume`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 기존 Workflow나 일정 회차의 안전한 진행 지점에서 이어서 실행한다. Skill은 재개 대상 하위 Task에서만 필요. |
| 입력 / 출력 | 기존 Workflow ID 또는 일정/회차 ID, `checkpoint_ref`, 이전 실행 바인딩, 필요한 경우 승인된 전이/재시도 승인 → 같은 Workflow/회차의 새 체크포인트와 재사용·시작·보류 목록. |
| 선행 / 완료 조건 | 잠금, 계획·프로필·정책을 확인하고 시작/종료 영수증을 대조한다. 유효 완료를 보존하고 새로 허용된 작업만 수행하며 미확정 실행은 보류한다. 진행 결과 및 이후 재개 가능 조건을 게시하면 재개 요청 처리가 완료된다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`, 재개되는 하위 Task가 허용하는 능력. `BINDING_CHANGED`, `LOCK_HELD`, `RETRY_NOT_AUTHORIZED`, `REQUEST_OUTCOME_UNCONFIRMED`. |
| Script 재사용 | [journal.py](../../runners/journal.py), [recovery.py](../../runners/recovery.py), [orchestrator.py](../../runners/orchestrator.py), [schedule.py](../../runners/schedule.py). |

<a id="qa-schedule-manage"></a>

### `qa.schedule.manage`

| 항목 | 명세 |
| --- | --- |
| 목적 / 필요 Skill | 승인 계획의 로컬 일정과 회차를 제어한다. Skill은 실행되는 하위 Task에서만 필요. |
| 입력 / 출력 | `action=register`: 대상/이름, 승인 계획, 시간대 포함 시작, 간격, 예산, 실행 프로필. `start/stop`: 일정 ID. `run`: 일정 ID와 슬롯. → 행동별 일정 등록 기록, 작업자 수명 주기 기록, 회차 결과/체크포인트 또는 중지 기록. |
| 선행 / 완료 조건 | `register`는 유효한 시간·바인딩과 새 일정 이름, `start/run/stop`은 기존 일정과 접근 권한이 필요하다. 의미 평가를 자동 예약하려면 무인 Judge 프로필이 검증돼야 한다. 등록 기록 게시, 작업자 시작 관측, 회차 결과/대기 게시, 중지 표식 게시를 각각 완료 조건으로 삼는다. 중지 뒤 작업자 종료 확인은 별도 기록한다. |
| 허용 도구 / 실패 유형 | `read.bound`, `run.script`, `write.record`, `manage.schedule`, 승인된 하위 Task 능력. `SCHEDULE_EXISTS`, `INVALID_SCHEDULE`, `LOCK_HELD`, `SCHEDULE_STOPPED`, `UNATTENDED_JUDGE_UNAVAILABLE`. |
| Script 재사용 | [schedule.py](../../runners/schedule.py), [journal.py](../../runners/journal.py), [budget.py](../../runners/budget.py). 기존 회차를 이어서 처리할 때는 `qa.workflow.resume`. |

<a id="host-bindings"></a>

## 호스트별 실행 인터페이스

| 호스트 | 선택과 전달 방식 | 실행 제약 |
| --- | --- | --- |
| Codex CLI/IDE 대화형 | 설치된 QA Skill은 `$` 언급 또는 `/skills`에서 선택할 수 있다. 이후 공통 Command ID와 Task 참조를 프롬프트로 전달한다. | 프로젝트 ID `qa.*`를 `/qa:*` 같은 Codex 네이티브 슬래시 명령으로 등록하거나 호출한다고 가정하지 않는다. 대상 CLI 버전의 기능을 확인한다. [Skill 호출](https://learn.chatgpt.com/docs/build-skills) · [Codex 명령 참조](https://learn.chatgpt.com/docs/developer-commands?surface=cli) |
| Codex CLI 비대화형 | 모델이 필요한 경우 `codex exec`에는 고정된 지시와 Task 참조를 전달할 수 있다. 일반 Script는 승인된 프로젝트 CLI를 직접 실행한다. | `codex exec --json`의 이벤트는 Codex의 실행 증거 소스다. 프로젝트 Task 결과의 스키마·해시 검증과 별도다. 무인 Judge 격리, 버전별 플래그 및 도구 없음은 후속 실증이 필요하다. [비대화형 실행](https://learn.chatgpt.com/docs/non-interactive-mode) |
| ChatGPT 호스트 | 사용 가능한 Skill을 선택하거나 호스트에 노출된 Command 설명을 읽고 공통 Task 요청을 만든다. 연결된 승인 실행기가 있으면 그 인터페이스로 Task와 증거 참조를 교환한다. | 호스트의 로컬 셸/저장소 접근이나 Codex `/` 명령을 전제하지 않는다. 실행 능력이 없으면 초안/조회처럼 제공된 능력만 수행하고 실행 요청은 `CAPABILITY_UNAVAILABLE`을 기록한다. ChatGPT Host QA의 관측은 Codex Runtime 결과와 별도다. [Skill 제공 범위](https://learn.chatgpt.com/docs/build-skills) · [호스트별 명령 범위](https://learn.chatgpt.com/docs/developer-commands?surface=cli) |
| 일반 CLI/CI | 승인된 프로젝트 CLI와 Task 입력을 직접 연결한다. 스케줄러는 승인된 Task 실행을 시작하고 종료·영수증을 보관한다. | 현재 명세를 읽는 별도 Registry 실행기나 Task CLI는 설치되어 있지 않다. 기존 Python CLI의 기능 범위에서만 실행할 수 있다. |

### 기존 CLI의 연결 범위

| 공통 Command | 현재 `python -B run_qa.py --target <id>`의 대응 진입점 |
| --- | --- |
| `qa.target.register`, `qa.plan.draft`, `qa.plan.freeze` | `--mode register`, `--mode draft --fixture-response ...`, `--mode smoke --freeze-plan ... --plan-spec ...`. 동결과 실행 승인은 구분한다. |
| `qa.runtime.run`, `qa.evidence.rules` | `--mode smoke --plan ... --plan-id ...`, `--mode rules --run-id ... --test-id ...`. |
| `qa.judge.evaluate`, `qa.outcome.combine` | `--mode evaluate`, `--mode unified`가 배치 평가 및 결합을 수행한다. 현재 라이브 평가 경로는 구 어댑터를 사용한다. 단일 투표 Task나 지정된 증거만의 별도 통합 CLI는 후속 연결 대상이다. |
| `qa.failure.analyze`, `qa.repair.propose`, `qa.repair.apply` | `--mode analyze`, `--mode repair`. 현재 repair는 제안과 적용을 한 경로에 포함한다. |
| `qa.evidence.import`, `qa.regression.verify` | `--mode regression`, `--mode pipeline --regression-only`의 회귀/가져오기 옵션. `--regression-stage`는 로컬 후보 Pipeline 경로다. 독립 가져오기 CLI는 설계상 분리다. |
| `qa.workflow.run`, `qa.workflow.resume` | `--mode pipeline`, `--mode pipeline --evaluate-only`, `--mode auto-repair`, `--mode pipeline --resume-pipeline ...`, 회차 `--mode resume`. |
| `qa.schedule.manage` | `--mode schedule-register`, `schedule-start`, `schedule-run`, `schedule-stop`. |

<a id="progressive-disclosure"></a>

## Progressive Disclosure

1. **발견** 호스트의 짧은 Skill 메타데이터 또는 [Command Registry](#command-registry)만 읽는다. 이 단계에는 대상 Skill, 케이스 본문, 루브릭, Trace가 포함되지 않는다. Codex CLI의 초기 Skill 목록에 설명이 생략되는 버전도 있으므로 명확한 Skill 이름과 명시적 ID 경로를 제공한다. [Skill 발견 동작](https://learn.chatgpt.com/docs/build-skills)
2. **업무 범위 확정** 선택한 Command 상세 섹션과 Task Contract의 [요청 형식](task-contract.md#task-request) 및 [상태](task-contract.md#task-states)를 읽는다. `skill_ids`가 있으면 [해당 Skill 항목](#skill-index)을 읽는다. 하위 단계는 필요해지는 시점에 자신의 명세와 Skill을 읽는다. 예를 들어 `qa.regression.verify`의 `plan` 단계는 Judge 지침을 로드할 필요가 없다.
3. **실행에 필요한 자료 열기** 해시가 확인된 요청 참조, 해당 사례/슬롯의 출처 줄·응답 바이트 범위, 승인 실행 계약 및 관련 Script 경로만 읽는다. 재개라면 [복구 규칙](task-contract.md#recovery)과 체크포인트를 먼저 읽고 미완료 단계에 필요한 자료만 추가한다. 원본 Plugin의 전체 지침은 대상 Runtime 밖의 제어 지시로 사용하지 않는다.
4. **호스트 제약 처리** 이 문서의 앵커는 범위 선택자다. 호스트가 파일 부분 읽기를 지원하면 해당 섹션만 가져온다. 전체 파일 읽기만 지원하는 호스트에서는 짧은 Registry를 먼저 제공하고 선택한 상세 섹션을 별도로 전달한다. 후속 배포에서 필요해지면 동일 앵커의 섹션을 개별 참조 문서로 투영할 수 있다. 이 단계에는 별도 Reader, `SKILL.md` 설치, 새 Command 런처가 포함되지 않는다.
