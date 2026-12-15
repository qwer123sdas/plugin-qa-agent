# Plugin QA V2 · Workflow 명세

상태 `설계 초안`. [Workflow YAML](workflow.yaml)이 상태·이벤트·후속 Command의 기준이며, [Loop Policy YAML](loop-policy.yaml)이 반복 및 예산 기준이다. Command ID와 인수/결과는 [STEP 2 카탈로그](skill-command-catalog.md), 시도와 산출물 형식은 [Task Contract](task-contract.md)의 리비전 1을 사용한다. 이 문서의 신규 상태 이름과 제어 동작은 V2 설계이며 현재 CLI 명령으로 설치되지 않았다.

## 기본 Chain과 실행 모드

```mermaid
flowchart LR
    I[init] --> S[inspect] --> P[plan] --> R[run] --> E[evaluate] --> G[regression] --> O[report]
    P --> A[초안 및 승인 대기] --> O
    E --> D[diagnose] --> F[repair] --> G
    G -->|확정 개선과 잔여 결함| D
    E -->|유효 판정 불일치| J[Judge Resolution] --> E
    R -->|안전한 실행 재시도 후보| C[recover] --> R
    G -->|우선 게이트 보류| O
    O -->|대기·차단·중단| U[resume] --> C
```

`full`은 등록 이후 승인 계획이 확보되면 Runtime으로 진행한다. 초안만 가능한 입력은 `plan_draft`에서 수집하고 승인 대기를 보고한다. `evaluate_only`는 새 대상 Runtime을 예약할 권한 없이 보존 배치를 대조해 평가한다. Judge 실행이 승인돼 있으면 누락된 평가를 완료할 수 있다. `auto_repair`는 확정된 Plugin 결함만 고치며, 수리 권한과 승인 한도는 명시적 입력이다. `regression_only`는 승인된 원본/후보 비교를 시작한다. `registered_occurrence`는 승인된 일정 설정을 해당 회차에 고정하여 같은 Workflow를 시작한다. 후보 비교가 요청되거나 후보가 생성됐을 때 회귀가 적용된다. 후보가 없는 승인 배치의 QA는 평가 뒤 보고할 수 있다.

### 네 가지 독립 상태

| 상태 축 | 값 | 적용 규칙 |
| --- | --- | --- |
| Task 실행 상태 | `READY`, `RUNNING`, `WAITING`, `BLOCKED`, `INTERRUPTED`, `FAILED`, `COMPLETED` | Command 계약의 수행과 산출물 게시를 나타낸다. `qa.outcome.combine`이 필수 실패를 정상적으로 보고하면 Task는 `COMPLETED`다. |
| QA 판정 | `PASS`, `FAIL`, `BLOCKED`, `INCONCLUSIVE`, `ERROR`, `SKIPPED` 또는 판정 전 필드 생략 | 승인 기준의 결과다. 개별 결과와 배치 집계는 별도 레코드에 저장한다. 실행이 없는 계획/복구 상태에 `PASS`를 부여하지 않는다. |
| 후보 상태 | `ABSENT`, `STAGED`, `HELD`, `VERIFIED`, `PENDING_APPROVAL` | 적용과 해시 검증 후 `STAGED`. 필요한 게이트를 충족하지 못하면 `HELD`. 전체 필수 비교가 검증된 후보만 `VERIFIED`, 검증 기록 게시 뒤 명시 승인 요청으로 `PENDING_APPROVAL`. `HELD` → `VERIFIED`는 같은 바인딩에서 남은 증거가 모두 충족됐을 때만 허용된다. 새 후보는 새 `candidate_id`를 가지며 이전 후보 상태는 보존한다. 게시 상태는 이 Workflow 범위에 없다. |
| Workflow 상태 | `RUNNING`, `WAITING`, `BLOCKED`, `INTERRUPTED`, `COMPLETED`, `FAILED`, `STOPPED` | 활동 중, 승인/의존 대기, 안전 조건 부족, 중단, 정상 보고, Workflow 오류, 정책/취소 중지를 구별한다. QA 실패나 비교 보류의 정상 보고는 `COMPLETED`가 가능하다. `COMPLETED`·`FAILED`·`STOPPED`는 같은 Workflow 실행의 종결 상태다. |

전이와 상태 변경은 이전 값과 근거를 체크포인트에 기록한다. 예를 들어 확정된 기능 결함을 보고했더라도 `Task=COMPLETED`, `QA=FAIL`, `Candidate=HELD`, `Workflow=COMPLETED`가 성립한다. 환경 차단의 기본 동작은 추가 예약을 멈추고 `Workflow=BLOCKED`를 기록하는 것이다. 차단 원인이 해결됐다는 증거와 승인된 재개 요청이 있어야 재개한다.

## Command 종료와 허용 후속 작업

공통 전이 우선순위는 YAML의 `global_precedence`를 따른다. 모든 활성 단계에서 무결성 위반, 취소 또는 예산 소진은 `report → STOPPED`, 환경/종속 작업 차단은 `report → BLOCKED`, 인터럽트는 `report → INTERRUPTED`, 승인 누락은 `report → WAITING`, 복구할 수 없는 실행/계약 오류는 `report → FAILED`다. 단계별 성공·도메인 결과는 아래와 같다. Command 완료는 다음 단계의 허가와 동일하지 않으므로 상태·결정 코드·증거를 함께 검사한다.

| 단계 / Command | 기록된 종료·결정 조건 | 허용 후속 단계 또는 Command |
| --- | --- | --- |
| `init` / `qa.workflow.run` 요청 입장 | 승인된 실행 모드·대상·캠페인 장부 확인 | `inspect` → `qa.target.register` |
| `inspect` / `qa.target.register` | 검증된 등록 기록 | `plan` → `qa.plan.freeze` 또는 승인 계획 재검증 |
| `plan` / `qa.plan.freeze` | 승인 계획 확보, 또는 초안 필요 | `qa.runtime.run`, `qa.evidence.import`, `regression_admit` 또는 `qa.plan.draft`. 모드나 승인 상태로 분기한다. |
| `plan_draft` / `qa.plan.draft` | 검증한 초안과 공백 기록 | `report`의 승인 대기. 재개 후 승인 확인 지점은 `plan`. |
| `evidence_import` / `qa.evidence.import` | 보존 Runtime 호환·불호환·미확정 | 호환 시 `qa.evidence.rules`. 불호환이면 실패 보고, 미확정이면 차단 보고. 하위 회귀/평가에서 검증된 Judge 영수증 가져오기도 허용. |
| `run` / `qa.runtime.run` | 시도 및 배치 기록 게시, 일시 오류, 처리 미확정 | `qa.evidence.rules`, `recover`, 또는 차단 보고. 관측된 Runtime/Plugin 실패는 재시도 승인과 독립 상태다. |
| `evaluate_rules` / `qa.evidence.rules` | 승인 규칙 결과 및 의미 평가 필요 여부 | `qa.judge.evaluate` 또는 `qa.outcome.combine`. Judge를 호출할 수 없는 Runtime 게이트는 관측 사유와 함께 결합한다. |
| `evaluate_judge` / `qa.judge.evaluate` | 검증된 표 또는 평가 불가 기록, 일시적 전송 오류, 요청 처리 미확정 | `qa.outcome.combine`, `recover`, 또는 차단 보고. 유효한 표의 점수는 재시도 조건이 아니다. |
| `evaluate_combine` / `qa.outcome.combine` | 통합 PASS, 확정 FAIL, 적격 불일치, 기타 유효 결과 | 후보가 있는 PASS → `regression_admit`, 후보 없는 PASS → 완료 보고. 확정 FAIL → `qa.failure.analyze`, 적격 불일치 → `judge_resolution`, 나머지 → 판정을 보존한 완료 보고. |
| `judge_resolution` / `qa.evidence.rules` | 승인 근거의 결정론적 재검토 완료 또는 기회 소진 | 원래의 `qa.outcome.combine` 또는 `qa.regression.verify` 단계로 결과를 **재집계**한다. 미해결 시 `INCONCLUSIVE`/`HELD`와 함께 보고한다. |
| `diagnose` / `qa.failure.analyze` | 확정 결함·수리 권한·개선 또는 시도 제한 확인 | 적격이면 `qa.repair.propose`. 변경 적격 없음 → 실패 유지 완료 보고. 반복 실패·수리 상한 등 정책 차단 → 중지 보고. |
| `repair_propose` / `qa.repair.propose` | 검증된 제안, 적격 변경 없음, 안전 재시도 후보, 처리 미확정 | `qa.repair.apply`, 완료 보고, `recover`, 차단 보고. |
| `repair_apply` / `qa.repair.apply` | 새 후보 해시와 diff 검증 또는 중복 후보 발견 | 새 후보 → `regression_admit`. 중복 후보 → 중지 보고. |
| `regression_*` / `qa.regression.verify` | 단계 계획·프로브·우선·전체 결과 및 후보 상태 | 아래 단계 규칙. 전체 비교 후 입증된 개선과 잔여 확정 결함이 있을 때만 `qa.failure.analyze`로 되돌아간다. |
| `resume` / `qa.workflow.resume` | 기존 체크포인트·실행 권한·차단 해소 증거 확인 | `recover` 또는 차단 보고. 재개 자체가 하위 작업을 직접 발송하지 않는다. |
| `recover` / 내부 검증 | 영수증 대조, 승인된 안전 재시도, 저장 커서 검증, 또는 불확실성 확인 | 원래 런/판정/제안 슬롯, 검증된 다음 단계, 또는 차단·중지 보고. 이 노드는 Task 결과로부터 Script가 전이하며 모델을 부르지 않는다. |
| `report` / 내부 결과 투영 | 보고 및 체크포인트 원자적 게시 성공 또는 게시 불가 | 요청된 완료/실패/중지/대기/차단/중단 상태. 게시 실패면 `FAILED`, 이전 스냅샷과 임시·부분 증거는 그대로 보존. |
| `qa.schedule.manage` / 일정 제어 | `register/start/stop`의 등록·작업자 시작 관측·중지 표식, 또는 `run` 회차 | 등록·시작·중지 자체에는 자동 후속 QA Command가 없다. 승인된 회차 `run`만 `qa.workflow.run`의 회차 진입 경로를 사용하며, 기존 회차 재개는 `qa.workflow.resume`을 사용한다. |

### 회귀 단계와 중첩 Task

`regression_admit`은 원본/후보 해시, 계획, 평가·Runtime 프로필, 반복·우선 정책의 비교 신원을 확인한다. 새 비교의 최초 등록에서만 회귀 횟수를 소비한다. 같은 후보의 동일 비교는 보존된 결과를 읽고, 계획/프로브/우선에서 끝낸 경우 승인된 다음 단계만 같은 비교 신원으로 진행할 수 있다. 전체 판정이 이미 종결된 비교를 처음부터 다시 만들지 않는다. 평가 프로필의 변경은 별도 승인과 양측 비교 가능성을 요구하며 같은 캠페인 예산을 사용한다.

`plan`은 호환 목록과 우선 게이트 조건을 계산하고 신규 모델 시작을 예약하지 않는다. `runtime-probe`는 필요한 경우 승인된 첫 우선 사례를 실행한다. `priority`가 통과하고 전체 실행이 승인된 경우 `full`로 진행한다. 실행 계약이 우선 게이트를 요구하지 않는 경우에만 승인된 전체 경로로 바로 갈 수 있다. 우선 보류·미확정 슬롯은 보고하며, 전체 비교에서 신규 회귀나 개선 없음은 자동 수리를 중단한다. 상위 단계에서 아직 발행할 명령이 있는 경우에도 완료된 하위 Task는 다시 발송하지 않는다. [기존 비교 규칙](../../runners/regression.py) · [우선 게이트 및 보존 증거](../../runners/orchestrator.py)

회귀 하위 Command의 순서는 `qa.evidence.import` → 미확보 `qa.runtime.run` → `qa.evidence.rules` → 미확보 승인 `qa.judge.evaluate` → `qa.outcome.combine`이다. 호환 증거는 해당 Task와 연결하여 시작 0건으로 처리한다. 우선 실행 증거는 동일 슬롯/프로필인 경우 전체 회귀에 가져올 수 있다. 모델 오류의 재시도는 하위 슬롯의 [Execution Retry](loop-policy.md#execution-retry)를 사용한다. 회귀 상위 단계 전체를 반복하거나, 판정 근거 재집계를 위해 Runtime·Judge를 다시 실행하지 않는다.

## YAML 평가 규칙과 검증 조건

1. YAML은 중복 키를 거부하며 등록된 스키마 버전, 유일한 노드와 이벤트, 등록된 Command 리비전, 대상 노드의 존재를 검사한다. `entry_commands`와 `child_dispatch`는 요청 입장 및 자식 호출 허용 목록이다. 하위 Command의 허용 도구와 상위 승인 범위의 교집합을 적용한다.
2. 실행기는 검증한 TaskResult·증거 및 예산에서 현재 노드의 이벤트를 한 개로 정규화한다. Command의 결과를 소비하는 전이에는 `task_status_routes`의 허용 이벤트와 해당 노드의 전이를 함께 검사한다. `READY`·`RUNNING`에는 종료 이벤트가 없다. 정책과 호스트에서 관측된 `global_precedence`의 조건은 Task 종료 전에도 적용할 수 있으며, 먼저 참인 항목이 우선한다. 그 밖의 이벤트는 현재 노드의 `transitions`에 정확히 한 행이 있어야 한다. 완료된 Task여도 해시나 증거가 맞지 않으면 성공 이벤트를 발생시키지 않는다. 승인되지 않은 이벤트/가드 불일치는 활성 상태에서 `FATAL_FAILURE`로 처리한다. 대기/차단 실행은 승인되지 않은 재개 요청으로 상태를 바꾸지 않는다.
3. 전이 행은 `[event, next, disposition?]`다. `report`에 들어갈 때 보고할 Workflow 상태를 저장한다. `$disposition`은 이 값 하나로만 해석한다. `$cursor`는 체크포인트에 봉인된 다음 단계이며 `dynamic_targets`에 없는 값은 허용되지 않는다. `event_constraints`는 선언된 모드·복구 시작점·검토 복귀점·필요 증거 사실을 AND 조건으로 검사한다. `bindings_on_edges`는 선택된 노드 경로를 저장한다. 복구·재검토의 목적지는 자유 텍스트나 도구 응답에서 읽어 정하지 않는다.
4. `charge_edges`의 카운터를 시작/전이 예약과 함께 원자적으로 소비한다. `judge_resolution_entry`는 `VALID_DISAGREEMENT`의 진입 전이, `suspended`는 세 대기 상태의 `RESUME_ADMITTED` 전이를 뜻한다. 개별 검토 한도가 끝난 불일치는 결합에서 `QA_OTHER_RECORDED`, 회귀에서 `PRIORITY_GATE_HELD`/`REGRESSION_HELD`로 정상 투영한다. 전역 한도가 소진된 경우 `BUDGET_EXHAUSTED`로 중지한다.
5. `PLAN_READY_*`는 승인된 계획과 모드 확인 뒤에만 발생한다. `DRAFT_NEEDED`는 같은 대상/입력 바인딩에서 앞선 초안이 없을 때만 발생한다. `REPAIR_ELIGIBLE`은 확정된 기능 결함·수리 승인·남은 한도 및 [개선 정책](loop-policy.md#repair-loop)을 모두 만족해야 한다. 추가 수리 없이 QA만 하도록 승인된 실행은 분석 후 보고한다. Judge의 유효한 FAIL은 `RETRY_CANDIDATE`의 입력이 될 수 없다.
6. `RETRY_*`는 물증이 확인된 동일 슬롯 재시도이며 원래 시작점과 일치해야 한다. `REUSED_*`는 확인된 호환 완료 영수증을 후속 단계로 전달한다. `RESTORED`는 명시적으로 입장한 `resume`에서만 발급하고, 단계의 미종료 하위 작업은 검증한 체크포인트 이후에서만 진행한다. `REVIEWED_*`는 저장된 원래 집계 지점으로 돌아가는 읽기/재집계 전이다. 개별 확인 결과 및 원 투표를 유지한다.
7. `report`에는 모델·대상 실행과 전이 재시도 권한이 없다. 정리 예약 시간으로 마지막 결과/부분 스냅샷을 한 번 게시한다. 게시 실패는 실제 오류를 보존하고 `FAILED`에 도달한다. 종결 노드는 후속 실행 간선이 없다. 대기 상태에는 자동 폴링 간선이 없으며 새 승인된 재개나 중지·만료 이벤트로만 진행한다.

## 체크포인트 및 실행 복구

| 기록 단위 | 필수 바인딩과 갱신 규칙 |
| --- | --- |
| 실행 루트 | `campaign_id`, `workflow_id`, 승인 범위, 최초 시각, 정책 해시, 계획/프로필/후보 연결, `revision`. 동일 작업의 세션·후보·실행자 교체는 같은 캠페인 장부를 참조한다. |
| 단계 체크포인트 | 현재 노드·이벤트·다음 커서·Workflow 상태·후보 상태·QA 결과 참조, 이미 결과가 있는 하위 Task, 별도 승인 참조, `previous_checkpoint_ref`. 전이와 카운터를 함께 커밋하고 이미 게시된 revision에는 쓰지 않는다. |
| 슬롯 및 시도 | 캠페인 아래 `Task/side/round/test_id/vote` 등의 논리 슬롯, 입력 해시, 고유 시도 ID, 시작·영수증·프로세스 종료 증거, 부분/누락 항목과 예산 예약. 회귀 슬롯 비교 신원과 재사용은 별도로 검증한다. |
| 보고 | 각 축의 최종/중간 상태, 관측 결과, 차단 사유, 재개 허용 여부 및 증거 인덱스를 연결한 스냅샷. 이전 보고와 원본은 수정하지 않는다. |

재개는 체크포인트 해시와 revision을 대조하고 작업 잠금을 확보한다. `WAITING`은 누락 승인/의존 증거, `BLOCKED`는 원인 해소 증거, `INTERRUPTED`는 자식 종료 및 외부 처리 증거를 확인해야 한다. 명시 재개가 입장하면 Workflow는 `RUNNING`으로 전이한다. 이 전이 자체로 미확정 슬롯의 실행이 승인되는 것은 아니다. Resume 입장 승인과 누적 카운터 확인이 끝난 뒤만 새로운 시작을 예약한다. 같은 승인 요청 ID의 재전달이나 잠금 경합은 이미 게시된 상태를 돌려주거나 거부하며 추가 실행을 만들지 않는다. 로컬 프로세스가 끝나도 외부 처리 여부가 미확정이면 보존·보류한다. 이전 정책의 승인된 1회 대체도 원래 기록과 승인 증거로 검증하고 V2 기본 정책에서는 미확정 상태를 새 슬롯으로 우회하지 않는다. [Task 복구 계약](task-contract.md#recovery)

일정 회차는 일정 ID와 슬롯의 조합을 사용한다. 동일 회차는 같은 Workflow 및 캠페인에 연결한다. 별도 회차는 일정 승인에 정의된 독립 할당량의 적용을 받되, 진행 중인 회차를 새 회차 ID로 다시 등록해 재개 한도를 우회할 수 없다.
