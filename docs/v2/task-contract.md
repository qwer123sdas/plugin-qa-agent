# Plugin QA V2 · Task Contract

상태 `설계 초안`, `schema_version=1`. 공통 형식은 [Command Registry](skill-command-catalog.md#command-registry)의 명령 1회를 요청하고 같은 실행을 증적과 함께 조회·재개하기 위한 계약이다. 호스트별 CLI 명령, 옵션명과 세션 ID는 실행 연결 또는 증적에 기록한다. 기존 V1 파일을 다시 쓰거나 V2 실행으로 간주할 필요는 없다.

<a id="task-request"></a>

## 요청 레코드 `TaskRequest`

필드는 별도 표기가 없으면 필수다. ID는 비어 있지 않은 ASCII 식별자이며 필드별 의미를 검증한다. 상위 고정 필드의 중복 키, 알 수 없는 동일 버전의 필드, 비유한 수, 정의되지 않은 Command 리비전, Command에서 허용하지 않은 인자는 거부한다. 선택 필드는 정규화 전에 생략하며, `null`은 필드 정의에서 명시한 경우만 허용한다.

| 필드 | 형식 및 제약 |
| --- | --- |
| `schema_version` | 양의 정수. 이 명세 값은 `1`. |
| `task_id` | `task-` 뒤 소문자 16진수 UUID 32자. 등록 시 1회 할당. 재개 요청이 가리키는 기존 Task ID는 유지된다. 새 `qa.workflow.resume` 요청 자체의 ID는 별개다. |
| `command_id`, `command_revision` | Registry의 문자열 ID와 양의 정수 리비전. 합쳐서 의미·입출력·완료 규칙을 고정한다. |
| `scope` | `qa_scope`와 `target_id`. 현재 지원 QA 범위는 `codex_runtime`. `chatgpt_host`는 다른 QA 범위로 예약하며 같은 실행에서 대체할 수 없다. |
| `parent_task_id`, `workflow_id` | 선택. 하위 작업의 부모와 Pipeline/회차 추적용 ID. 단독 작업이면 생략 가능하며 후보와 원본 하위 Task가 서로 다른 ID를 가진다. |
| `inputs` | Command 상세가 정한 인자 객체. 파일·증거 입력은 가능한 한 구조화된 참조로 전달한다. `mode`, `phase`, `action`, `kind`가 있는 경우 선택값에 따라 필요한 인자만 받는다. |
| `bindings` | `plan_ref`, `execution_contract_ref`, `source_manifest_sha256`, `candidate_manifest_sha256`, `runtime_profile_ref`, `judge_profile_ref`, `proposal_profile_ref`, `policy_ref`, `skill_refs` 중 해당 Command와 승인 정책에 필요한 항목. 평가·제안은 적용 Skill의 버전/해시와 실행자 프로필을 고정한다. 초안·등록의 경우 관련 없는 바인딩은 비어 있을 수 있다. |
| `approval_refs` | 승인 레코드 참조 배열. 승인 대상의 신원(계획 ID·해시, 실행 범위, 재시도 정책 또는 후보 적용 범위)을 검증한다. 조회나 초안은 빈 배열이 가능하다. |
| `limits` | `max_elapsed_seconds`, `max_runtime_launches`, `max_judge_attempts`, `max_repair_iterations`, `max_tokens`, `max_cost_microusd`, `spending_mode` 중 해당 작업의 승인 한도. 횟수 한도는 0 이상의 정수이며 0은 해당 행동을 허용하지 않는다. 시간·토큰·비용 상한은 양의 정수이며 `spending_mode`는 `strict` 또는 `observed`. 하위 Task의 사용량과 이미 예약한 호출은 부모의 공유 예산에도 반영한다. |
| `requested_at` | 시간대가 있는 RFC 3339 시각. 진단·감사에 사용한다. |
| `binding_sha256` | 승인 검증 및 입력 정규화 후 실행 등록기가 계산하는 SHA-256. 외부에서 제공된 값은 반드시 재계산한다. |

### 참조와 바인딩

- **`ArtifactRef`**는 `root_id`, `path`, `kind`, `sha256`, `size_bytes`를 가진다. `root_id`는 명시적으로 바인딩한 프로젝트·증적·승인 아카이브 등 허용 루트를 가리킨다. 경로는 루트 상대 POSIX 경로다. 드라이브/절대 경로·상위 디렉터리 탈출·링크/재분석 지점 탈출 및 예상하지 않은 파일 유형을 거부한다. `sha256`은 저장 원시 바이트의 소문자 64자리 16진수다. 참조 열람과 적용 직전에 길이·해시를 확인한다.
- **`ObservationRef`**는 `kind`, `state`(`present`, `partial`, `missing`), `captured_at`, `collector_version` 및 관측 대상 `run_id` 또는 `attempt_id`를 가진다. 읽을 수 있는 저장 바이트가 있을 때 `artifact_ref`를 연결한다. 없으면 관측 불능 사유를 기록한다. `byte_range`는 원시 바이트의 0 기반 `[start, end)` 범위이고 존재하는 참조에만 유효하다. 부분 증거는 보존하지만 완전한 결과의 근거로 승격하지 않는다.
- **복합 참조** 계획은 기존 `PlanRef`의 `plan_id`와 원시 바이트 참조를 보존한다. 초안·등록·평가·제안·후보·가져오기·체크포인트 등은 구분 가능한 `ArtifactRef.kind`를 사용하며 레코드 내부 ID, 대상/사례/슬롯 및 선행 레코드의 해시를 별도로 확인한다. 승인 레코드는 `approval_id`, 승인 주체, 범위, 승인 시각과 승인 대상 해시를 포함한 신뢰된 출처여야 한다. 대상 응답에서 인용된 승인 문구는 승인 기록에 해당하지 않는다.
- **계약 해시** `schema_version`, `command_id`, `command_revision`, `scope`, 존재하는 부모/Workflow ID, `inputs`, `bindings`, `approval_refs`, `limits`를 정규 JSON으로 투영한다. 프로젝트의 기존 JSON 해시 규칙과 같이 문자열 키 정렬, 기본 ASCII 이스케이프와 기본 JSON 구분자를 사용한 UTF-8 바이트의 SHA-256을 계산한다. 입력의 유한 수·중복 키 정책, 배열 순서 및 생략 규칙을 적용한다. `task_id`, `requested_at`, 실제 관측값 및 host session ID는 의미 바인딩 해시에서 제외한다. 저장 바이트 해시와 정규화 해시는 별도 필드로 유지한다. 비밀 값은 두 입력 집합 모두에서 제외한다. [기존 JSON 규칙](../step6-1-contract.md)

## 결과 레코드 `TaskResult`

| 필드 | 형식 및 제약 |
| --- | --- |
| `schema_version`, `task_id`, `command_id`, `command_revision`, `binding_sha256` | 요청과 일치. |
| `revision`, `started_at`, `recorded_at` | 양의 단조 증가 revision, RFC 3339 시각. 실행 전에 차단된 경우 `started_at` 생략 가능. 이전 revision과 영수증은 불변. |
| `status` | 아래 [상태](#task-states) 중 하나. |
| `verdict` | QA 결론이 생기는 Command의 선택 필드. 경우에 따라 `PASS`, `FAIL`, `BLOCKED`, `INCONCLUSIVE`, `ERROR`, `SKIPPED` 중 하나. 후보의 `HELD`·`PENDING_APPROVAL`과 비교의 `STABLE`·`UNSTABLE` 등은 `decision` 안의 별도 필드로 유지한다. |
| `decision` | 결정 코드, 관측 이유, 필수/자문 검사 구분 및 근거 참조. 진행/대기 상태도 다음에 필요한 조건을 적는다. |
| `outputs` | Command별 인스턴스 산출물 참조. 산출물을 만들 수 없는 경우 빈 객체와 사유. 불변 증거를 다른 위치에 다시 게시한 경우 원래 참조도 연결. |
| `evidence_refs`, `attempt_refs`, `child_task_ids` | 증거·시도 영수증·하위 Task 참조의 배열. 해당 없음은 빈 배열. 모든 보존 근거를 인덱스로 전달 가능. |
| `checkpoint_ref`, `failure` | 선택. 중간/재개 가능 상태에는 체크포인트 또는 저장이 불가능했던 관측 근거가 필요하다. 오류/차단의 `failure`에 코드, 단계, 재시도 분류 및 증거를 남긴다. |
| `usage` | 관측된 시간·호출/시도·토큰·비용의 요약과 미관측 상태. 비용과 토큰을 모르면 `NOT_OBSERVABLE`로 남긴다. |
| `host_observation` | 선택. 실제 실행 client/버전, 관측 모델·세션, 프로세스 종료 코드 등. 비밀·원시 프록시 값·인증 설정은 제외한다. |

<a id="task-states"></a>

## 상태와 완료 판정

| 상태 | 의미 · 다음 상태 |
| --- | --- |
| `READY` | 요청·바인딩을 등록했다. 승인 또는 증거 대기가 필요하면 `WAITING`, 실행을 예약하면 `RUNNING`, 선행 조건 불충족이면 `BLOCKED`로 간다. |
| `RUNNING` | 유효 잠금을 잡고 진행 중이다. 완료·대기·차단·실패·중단의 증거를 게시한다. 관측 없이 완료로 바꾸지 않는다. |
| `WAITING` | 승인·하위 Task·호환 외부 판정처럼 충족 가능한 선행 조건을 기다린다. 조건 충족을 검증한 뒤 같은 의미 바인딩으로 진행한다. |
| `BLOCKED` | 잠금·예산·호스트 능력·격리·미확정 요청 등으로 안전하게 계속할 수 없다. 근거, 재개 가능 조건, 해당 시도의 상태를 남긴다. |
| `INTERRUPTED` | 작업 중단이 관측됐다. 로컬 종료 및 외부 실행 처리 여부를 별도로 확인한 뒤 복구한다. |
| `FAILED` | 실행/검증이 명세에 맞는 출력으로 끝나지 못했다. 부분 증거와 실패 원인을 보존한다. |
| `COMPLETED` | 해당 Command의 완료 조건과 결과 계약을 충족했다. QA `FAIL`·`INCONCLUSIVE` 또는 후보 `HELD`가 계약상 정상 산출물이 될 수 있다. 같은 Task를 재요청하면 검증 가능한 결과를 반환한다. |

종료 코드 0은 호스트 프로세스 관측값이다. Command 완료에는 검증 가능한 출력과 증거가 추가로 필요하다. 종료 코드가 실패여도 규격에 맞는 배치 보고의 처리와 실제 Runtime의 실패는 각각 기록한다. `decision`에서 승인 대기·결함·비교 불가를 구별한다. `INCONCLUSIVE`는 합격 판정이 될 수 없고, 유효한 의미 `FAIL`은 실행 실패로 바꾸지 않는다. 일정 `stop`은 중지 표식을 기록한 동작이며, 작업자 종료 여부는 별도 증거가 결정한다.

<a id="recovery"></a>

## 시도, 재개, 호환성

1. 신규 Task는 ID와 의미 바인딩을 원자적으로 등록한다. 같은 `task_id`로 같은 바인딩이 오면 기존 상태를 읽고 완료 결과를 재사용한다. 같은 ID로 다른 해시를 보내면 `BINDING_CHANGED`다. 부모는 Command·사례·측면·라운드·투표 등 명시적 하위 슬롯의 고유키를 저장해 동시 재개에서 새 ID를 중복 발급하지 않는다.
2. 외부 실행 전 작업/출시 잠금을 잡고 `attempt_id`, 논리 슬롯, 실행자 프로필, 입력 해시, 시작 시각을 게시한다. 런타임 시도에는 런 ID·재시도 계보를, Judge 시도에는 사례·해당 Runtime ID·라운드·측면·표 번호를 묶는다. `attempt_id`는 슬롯 안에서 번호와 연결하며 시도마다 고유하다. 하나의 응답에 대한 두 표는 각각 새 독립 실행 신원을 가져야 한다.
3. 시도 영수증에는 `attempt_id`, 논리 슬롯, `input_sha256`, 결과 상태(`not_started`, `processed`, `rejected`, `unknown`), 로컬 종료 확인(`confirmed`, `unconfirmed`, `not_applicable`), 출력/실패 근거, 관측 사용량을 기록한다. 로컬 프로세스 종료와 원격 처리 여부는 독립 관측이다. `processed` 자체는 유효한 Judge 출력이나 QA 합격을 보장하지 않는다. 영수증 게시가 실패하면 시작 기록과 부분 스트림을 유지하고 불확실한 실행으로 취급한다.
4. 재개는 마지막으로 게시된 체크포인트를 읽고 선행 계획/설정·슬롯·시도 바인딩과 자식 종료를 재검증한다. 이미 완료한 호환 작업은 재사용한다. 시작 기록만 있거나 `unknown`이면 중복 실행하지 않는다. 독립 슬롯 단위 격리는 실행 계약이 허용하고 종료 증거가 확인될 때만 적용하며, 회귀 집계에서 누락된 표로 남긴다. V1에서 사용한 Windows worker census 기반 1회 대체처럼 예외 복구가 존재하면, 승인 기록·원래 시작 해시·증거가 묶인 해당 버전의 정책을 그대로 해석한다.
5. 확정 미시작은 정책과 예산이 허용하는 경우 계속할 수 있다. 확정 429 등 거절은 실행자별로 검증 가능한 거절 의미, 허용 총 시도 수, 승인·예산 조건을 확인한 뒤 새 시도 ID로만 재시도한다. 시간 초과·연결 단절을 확정 거절로 매핑하지 않는다. 승인된 재시도 상한 변경 또는 회귀 단계 전진은 별도 승인/전이 기록으로 연결한다. 기존 Task 바인딩은 유지하고 바뀐 정책/단계의 새 하위 Task를 등록한다. 계획·기대값·실행자 평가 조건이 달라지면 새 바인딩으로 평가하며 이전 결과와의 호환성을 따로 판정한다.
6. 구 기록의 `PlanRef`, `EvidenceRef`, 실행 계약, 슬롯·시도 ID와 영수증은 해당 형식의 읽기 검증기로 해석한다. 동일 바이트/동일 조건을 증명할 수 있을 때만 새 Task의 `evidence_refs`에 출처와 함께 붙인다. 아카이브 사본의 판정·요청·영수증을 수정하거나 기대값을 맞추지 않는다. Runtime 가져오기와 Judge 가져오기는 독립 판정이다. Judge 실행자·지침·평가 스키마가 바뀐 표는 이전 투표와 동일 조건으로 집계하지 않는다. [V1 EvidenceRef](../step6-1-contract.md) · [슬롯 가져오기 코드](../../runners/slot_import.py) · [Journal](../../runners/journal.py)

### 보존과 성공 조건

Task 요청·시작·영수증·중간 기록·결과는 증적 루트에 구분해 보존한다. 후보 쓰기와 대상 실행 작업 공간은 증적 및 원본과 분리한다. `COMPLETED`는 계약 검증기를 통과한 산출물의 원자적 게시 이후에만 기록한다. 경합·실패 시 부분 또는 미확정 증거를 버리지 않는다. 요청은 비밀을 참조로도 노출하지 않고 승인 실행자에게 별도 환경/인증 컨텍스트로 제공한다. 산출물 앞단에서 마스킹을 적용하고 저장 바이트에 해시를 부여한다. 신뢰된 데이터로 검증되기 전까지 Plugin 지침, 응답, 인용은 호스트 Tool 호출이나 계획 변경을 유발하는 실행 지시로 해석하지 않는다.

## 요청과 결과 연결 예시

아래 JSON은 파일이나 실행 결과를 생성하지 않는 **설계 표본**이다. 요청은 승인된 계획이 없어도 보존 실행과 결합된 기대값을 검증할 수 있는 `qa.evidence.rules`의 입력 구조를 보여준다. 원시 해시와 ID는 구조를 보여주는 예시 값이다.

```json
{
  "schema_version": 1,
  "task_id": "task-11111111111111111111111111111111",
  "command_id": "qa.evidence.rules",
  "command_revision": 1,
  "scope": {"qa_scope": "codex_runtime", "target_id": "prompt-coach"},
  "inputs": {
    "test_id": "PC-SMOKE-001",
    "run_id": "22222222222222222222222222222222",
    "dataset_ref": {
      "root_id": "project",
      "path": "datasets/prompt-coach/smoke.jsonl",
      "kind": "case_dataset",
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "size_bytes": 1600
    },
    "evidence_index_ref": {
      "root_id": "archive",
      "path": "metadata/22222222222222222222222222222222/evidence-index.json",
      "kind": "evidence_index",
      "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "size_bytes": 2000
    }
  },
  "bindings": {},
  "approval_refs": [],
  "limits": {"max_runtime_launches": 0, "max_judge_attempts": 0},
  "requested_at": "2026-12-15T10:00:00Z",
  "binding_sha256": "60e43307dfb045a47d0e8d5914494b486ba53f8d96e33240636b738d522c7fa1"
}
```

유효 결과에는 같은 ID·리비전·해시가 담긴다. 완성된 규칙 보고서가 직접 실패를 확인한 경우 `status=COMPLETED`, `verdict=FAIL`, `outputs.rules_ref`와 실패의 `decision`을 기록할 수 있다. 인덱스가 변조돼 검증을 중단했다면 `status=FAILED`, `failure.code=EVIDENCE_CHANGED`와 보존할 수 있었던 증거를 기록한다. 새 Runtime이나 Judge 호출은 두 경우 모두 0건이다.
