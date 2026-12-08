# STEP 6.1 데이터 계약

## 기존 입력과 실행 기록

두 데이터셋은 각자의 JSONL 파일에서 읽는다. 필수 필드는 `test_id`, `invocation` (`explicit_skill`), `input`, `expected`다. `expected`는 `required_behaviors`, `required_response_structure`, `forbidden_behaviors`, `expected_language`, `source_requirement_references`를 포함한다. `response_contains`와 `response_excludes`가 있으면 기존 리터럴 검사를 사용한다. 기존 선택 필드는 `target_id`, `skill_name`, `required_tools`, `optional_tools`, `environment`, `timeout_seconds`, `retry`, `skip_reason`이다.

`prepare_cases`는 대상의 검증된 매니페스트를 사용해 `path:line` 또는 `path:first-last` 출처를 대조한다. `RunRequest`에 런타임 설정과 `PreparedInputs`를 넘긴다. `PreparedInputs`는 원본 매니페스트, 원본 메타데이터와 데이터셋의 경로·원시 SHA-256, 입력 UTF-8 SHA-256, 기대값 JSON SHA-256을 보유한다. 기존 CLI 사용법으로 이 형식의 배치를 실행할 수 있다. 동결 계획 실행은 별도로 승인한 계획 ID를 사용한다.

`read_run_record`는 `run_metadata.json` 또는 종료 무결성 레코드를 읽어 실행 ID·종료 상태·발행된 판정을 투영한다. 구형 `qa_evaluation: "not_run"`은 관측된 판정으로 간주하지 않는다. `read_batch_record`는 `batch.json`의 케이스·시도 목록을 읽고 중복 테스트 ID와 실행 ID를 거부한다. 누락된 계획·사용량·판정 등은 `NOT_OBSERVABLE`이다. 보존된 실행의 절대 경로는 아티팩트 탐색에 사용하지 않는다.

## 버전 1 레코드와 해시

| 레코드 | 계약 |
|---|---|
| `Requirement` | `schema_version: 1`, 고유 `requirement_id`, `skill_id`, `statement`, `level` (`must/should/forbidden`), `observation` (`deterministic/semantic/manual/unobservable`), `source`가 필수다. `conditions`, `importance`, `ambiguity`는 선택 필드다. 출처에는 프로젝트 상대 POSIX 경로, 1부터 시작하는 포함 줄 범위, 원시 파일 SHA-256이 필요하다. |
| `FrozenCase` | `schema_version: 1`, 기존 `test_id`, 1부터 시작하는 JSONL 줄 번호, 요구사항 ID 목록, `kind`, 단언 목록, 입력·기대값·루브릭·런타임 SHA-256을 남긴다. 실제 입력과 기대값은 원래 JSONL 줄에서 읽는다. 단언은 계획 전체에서 고유한 `assertion_id`, 연결된 `requirement_id`, JSONL 기대값의 `expected_field`, 선택 `rubric`을 갖는다. 루브릭 해시는 단언 전체를 포함한다. |
| `PlanRef` | `schema_version: 1`, `plan_id`, 보관 경로, 계획 원시 SHA-256을 가진다. 계획 본문은 대상·데이터셋 경로, 원본 매니페스트와 원본 메타데이터·데이터셋 해시, 승인 명세와 동결 시각, 동결 케이스를 포함한다. 새 실행 기록은 계획 ID와 SHA-256을 연결한다. |
| `EvidenceRef` | `schema_version: 1`, 기록된 `run_id`, 아티팩트 종류, 아티팩트 루트 상대 POSIX 경로, 저장된 바이트 SHA-256과 길이, 수집 상태 (`present/partial/missing`), 수집 시각과 수집기 버전을 가진다. 선택 `byte_range`는 0부터 시작하며 끝은 제외한다. 구형 A/B의 개별 실행 ID가 없으면 `NOT_OBSERVABLE`로 남기고 실험 ID와 A/B 경로로 귀속시킨다. 결측 참조의 해시·길이는 `NOT_OBSERVABLE`이다. |
| 판정 축 | `Axis`는 CLI 완료, 직접 주입, 발견, 최종 응답, 필수·보조 도구, 기대 행동, 의미 평가, 환경, 원본·실행 무결성, 증거 완전성을 정의한다. 도구 축은 도구별 상태를 가진다. 가능한 상태는 `PASS`, `FAIL`, `BLOCKED`, `DEGRADED`, `INCONCLUSIVE`, `NOT_APPLICABLE`, `NOT_OBSERVABLE`이다. 케이스 집계는 기존 러너의 판정을 사용한다. |

기대값, 런타임 설정, 계획 ID에 사용하는 JSON 정규화는 기존 `json_sha256`과 같다. Python `json.dumps(value, sort_keys=True)`의 기본 ASCII 이스케이프·구분자를 적용한 UTF-8 바이트에 SHA-256을 계산한다. 계획 ID는 이 본문 해시에 `plan-`을 붙인다. 저장 형식은 키 정렬, ASCII 이스케이프, 공백 2칸 들여쓰기 및 마지막 LF를 적용한 UTF-8이다. 이 저장 바이트에도 별도의 SHA-256을 기록한다. JSONL과 출처·증거는 저장된 원시 바이트를 해싱한다. UTF-8 JSON의 중복 키 및 비유한 수는 거부한다.

## 승인과 실행

승인 명세 JSON의 최상위에는 `schema_version: 1`, 시간대를 명시한 `approved_at`, `requirements` 배열, `cases` 배열이 필요하다. 케이스 연결은 `test_id`, `requirement_ids`, `kind` (`normal/exception/boundary/regression`), `assertions`를 사용한다. [계약 검증 fixture](../tests/test_contracts.py)는 기존 기대값을 읽어 연결하는 예시를 제공한다.

```powershell
python -B run_qa.py --target prompt-coach --mode smoke --dataset datasets/prompt-coach/step5-runtime.jsonl --plan-spec approved-spec.json --freeze-plan approved-plan.json
python -B run_qa.py --target prompt-coach --mode smoke --plan approved-plan.json --plan-id <approved-plan-id>
```

동결 명령은 새 파일을 만들고 계획 ID와 계획 원시 SHA-256을 출력한다. 동일 경로에 덮어쓰기는 거부된다. 승인한 ID는 계획 파일과 독립적으로 보관한다. 실행 시 승인 ID를 대조하고 현재 대상과 데이터셋으로 계획을 재구성한다. 배치 사전 점검 전에 해시를 확인하고, 각 시도에서 기존 무결성 점검을 거쳐 서브프로세스 시작 직전에 계획 원시 바이트와 데이터셋·기대값·런타임 파라미터를 다시 확인한다. 승인 시의 설정이 달라졌다면 원인을 검토하고 새 계획을 승인해야 한다.

| 오류 코드 | 거부 조건 |
|---|---|
| `DUPLICATE_ID` | 테스트, 요구사항, 단언 또는 배치 내 식별자 중복 |
| `UNKNOWN_REQUIREMENT` | 선언되지 않은 요구사항 ID 연결 |
| `BROKEN_REFERENCE` | 범위 밖 파일·줄·바이트 참조, 누락된 케이스, 연결되지 않은 기대 필드 |
| `SOURCE_CHANGED` | 선언한 출처 해시가 현재 원본이나 검증 매니페스트와 다름 |
| `EXPECTATIONS_CHANGED` | 승인 후 의미상 기대값 또는 요청의 실행 가능한 기대 조건 변경 |
| `DATASET_CHANGED` | 준비 이후 데이터셋 원시 바이트 변경 |
| `PLAN_CHANGED` | 계획 바이트, 루브릭, 승인 ID 또는 동결된 실행 입력 불일치 |
| `EVIDENCE_CHANGED` | 보존 증거를 참조로 다시 읽을 때 원시 바이트 해시 또는 길이 불일치 |

배치 사전 점검 전 오류는 CLI 종료 코드 2로 전달된다. 러너 진입 이후 계획 검증 실패는 모델을 시작하기 전에 중단되며, 실행 메타데이터와 종료 무결성 레코드에 실패 코드가 남는다.

## 보존 증거 재생

`runners.historical.replay_run`은 저장된 CLI 기록, JSONL, 텔레메트리, 응답을 기존 판정기로 읽는다. 직접 주입 근거는 해당 아티팩트의 `explicit/ok`다. 시간 초과의 부분 trace와 빈 응답 파일은 원래 상태로 남으며, 완성 응답을 관측할 수 없으면 `NOT_OBSERVABLE`이다. 구형 무결성 공백도 동일한 상태로 표시한다. 재생 결과는 새 실행 건수에 포함하지 않는다.

```powershell
python -B -m unittest discover -s tests -p test_contracts.py -v
python -B -m unittest discover -s tests -v
```
