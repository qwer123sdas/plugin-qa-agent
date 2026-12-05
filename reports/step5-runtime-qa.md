# STEP 5 Runtime QA 안정화

다중 케이스 판정, 사전 점검, 증거 수집 및 자동 보고서를 구현했다. STEP 4 실제 trace 회귀 검증과 STEP 5 Windows 사전 점검은 완료했다. STEP 5에서 Prompt Coach 모델 응답을 새로 확인하는 작업은 인증이 없어 차단됐다.

## 변경 사항

- STEP 4의 CLI 종료 코드 0은 JSONL에 기록된 자식 명령 실패를 반영하지 않았다. 기존 실행 상태는 유지하고, 명령의 Item ID, 실행 파일, 원본 상태, 종료 코드, 실패 출력, 필수 여부, trace 줄 번호를 독립 QA 판정에 사용한다. 손상된 stdout JSONL은 원본 stdout과 줄 번호를 보존한다. [STEP 4 보고서](runtime-poc-report.md) · [판정 모듈](../runners/qa_evidence.py) · [Runner](../runners/codex_runner.py)
- 사전 점검은 고정 파일만 읽는 Codex 명령을 실행한다. 공통 인증 및 호스트 차단은 모델 배치를 중단하고, 개별 셸 차단은 해당 셸이 필수인 케이스에 적용한다. 샌드박스 파일 쓰기와 외부 네트워크 접근 권한은 요청하지 않는다. [사전 점검 모듈](../runners/preflight.py)
- JSONL을 한꺼번에 검증하고 케이스별 독립 작업 공간과 고유 실행 ID로 순차 실행한다. 기본 시도 수는 1회다. 명시적으로 선언한 timeout만 최대 3회까지 시도하며, 모든 시도의 근거 경로를 유지한다. 배치 집계는 케이스별 마지막 판정을 사용한다. [CLI](../run_qa.py) · [배치 및 자동 보고서](../runners/batch.py)
- 작업 트리의 무결성 체크포인트를 QA 판정에 연결했다. 원본과 실행 입력의 변경은 실행 시스템 오류에 반영하고, 필수 무결성 관측이 비어 있으면 전체 성공을 확정하지 않는다. [무결성 체크포인트](../runners/integrity.py) · [Runner 판정 연결](../runners/codex_runner.py)
- 새 Runtime QA 데이터셋에 정상 요청, PowerShell 필수 예외, 대상이 생략된 경계 요청을 정의했다. 기존 Plugin과 smoke 기대값은 유지했다. [STEP 5 데이터셋](../datasets/prompt-coach/step5-runtime.jsonl) · [운영 문서와 상태 정의](../README.md#step-5-batch-qa)

## 단위 및 회귀 검증

`python -B -m unittest discover -s tests -v`로 24개 테스트를 실행했다. Fixture는 CLI 성공과 필수 도구 실패, 선택 도구 실패 경고, Skill 주입 실패와 미확인, CMD 성공, 응답 조건 위반, timeout과 손상된 trace, 잘못된 입력과 중복 ID, 공통 인증 차단, 재시도, 실패 후 다음 케이스 실행, 집계를 검증한다. [Runner 테스트](../tests/test_codex_runner.py) · [판정 및 STEP 4 재생 테스트](../tests/test_qa_evidence.py) · [배치 테스트](../tests/test_batch.py)

실제 STEP 4 최종 trace, CLI stderr, telemetry, 응답을 다시 판정했다. CLI 완료, 명시적 Skill 주입, 최종 응답 일치가 확인됐다. 동일한 관측값에서 PowerShell을 필수로 지정하면 `BLOCKED`가 됐다. 선택으로 두면 도구 실패 경고가 기록된다. 고정된 기존 데이터셋에는 자동 실행 가능한 응답 조건이 없어 새 자동 판정에서는 `INCONCLUSIVE`로 남는다. [STEP 4 trace](../artifacts/traces/8d3e35d9fb944a81b5e7bf523fd33d15/trace.jsonl) · [Telemetry](../artifacts/traces/8d3e35d9fb944a81b5e7bf523fd33d15/telemetry.json) · [응답](../artifacts/responses/8d3e35d9fb944a81b5e7bf523fd33d15/response.md)

## STEP 5 실제 실행

초기 배치는 관리형 실행 범위에서 QA 전용 홈 접근이 거부됐다. 승인된 재실행에서는 기존 Windows 읽기 전용 샌드박스, 승인 금지, 샌드박스 네트워크 비활성화 조건에서 Codex CLI 0.174.0의 app-server를 실행했다. Skill 파일, 작업 디렉터리, 저장 영역, CMD 고정 파일 읽기가 통과했다. PowerShell은 시작 표시와 고정 파일 읽기 모두 종료 코드 `-65536`과 `0x8009001D`를 반환했다. API 키와 전용 로그인은 모두 확인되지 않아 모델 케이스를 시작하지 않았다. [초기 실행 근거](../artifacts/metadata/batch-0be043eac9b746a892803ba3a720945f/preflight.json) · [재실행 Preflight](../artifacts/metadata/batch-82726f423d204e89948f0d55231412d6/preflight.json)

| 케이스 | 모델 Runtime QA | 근거 |
|---|---|---|
| PC-RUNTIME-001 정상 요청 | BLOCKED | [실행 메타데이터](../artifacts/metadata/0744d899a0264b739713f587c7ec04f7/run_metadata.json) |
| PC-RUNTIME-002 PowerShell 필수 | BLOCKED | [실행 메타데이터](../artifacts/metadata/583efdfe76784ab0afba7db9b4b71b23/run_metadata.json) |
| PC-RUNTIME-003 대상이 생략된 요청 | BLOCKED | [실행 메타데이터](../artifacts/metadata/11d92f7e7d9e4ca0bb77719612234fd3/run_metadata.json) |

재실행 집계는 PASS 0, FAIL 0, BLOCKED 3, ERROR 0, INCONCLUSIVE 0, SKIPPED 0이며 배치 종료 코드는 1이다. 모델 호출과 케이스 재시도는 0건이다. STEP 5 API 토큰 사용량과 비용은 `NOT_OBSERVABLE`이다. [자동 Markdown 보고서](../artifacts/metadata/batch-82726f423d204e89948f0d55231412d6/report.md) · [배치 JSON](../artifacts/metadata/batch-82726f423d204e89948f0d55231412d6/batch.json)

## 완료 범위와 STEP 6

STEP 5의 구현, 회귀 검증, 실제 사전 점검은 완료했다. 실모델 재검증은 인증 차단 상태다. 현재 판정기는 선언된 문자열 조건을 평가하며 자유서술 기대값의 의미 충족 여부는 `NOT_OBSERVABLE`로 기록한다. PowerShell 초기화 문제와 ChatGPT Host Runtime QA는 이번 범위 밖이다.

STEP 6의 케이스 생성 스키마와 오프라인 검증은 착수할 수 있다. 생성 케이스를 실런타임 결과에 연결하기 전에 승인된 전용 인증으로 정상 및 경계 케이스의 새 응답과 Skill 주입을 확인하고, 동일 배치에서 PowerShell 필수 케이스만 차단되는지 확인한다.
