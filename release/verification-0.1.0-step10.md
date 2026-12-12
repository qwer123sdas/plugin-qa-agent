# Plugin QA Agent 0.1.0 · STEP 10 후속 검증

2026-12-11 · 대상 버전 **0.1.0** · 운영 배포 보류

예약 실행, 지속 재개, 배치 예산을 구현했다. 버전은 기존 [검증 기록](verification-0.1.0.md)과 [패키지 설정](../pyproject.toml)의 `0.1.0`을 따랐다. 기존 배포 보류 판정을 유지했다.

## 완료 기준

| 완료 기준 | 확인 결과와 근거 |
| --- | --- |
| 한 번 등록한 일정의 자동 실행과 중지 | **확인.** 실제 로컬 스케줄러가 두 회차를 자동으로 처리했다. 중지 표식 설정 후 워커 종료 코드 0을 확인했다. 이 시험의 모델 호출은 0건이며 Runtime 사전 점검 결과는 `BLOCKED`였다. [워커 로그](../artifacts/metadata/step10-verification-0.1.0/worker.log) · [회차 및 종료 기록](../artifacts/metadata/step10-verification-0.1.0/worker-summary.json) |
| 같은 회차의 동시·직렬 중복 방지와 다음 회차의 독립 실행 | **확인.** 로컬 별도 프로세스가 잠금 경쟁에서 거절됐다. 실제 Codex Runtime에서 첫 회차 재호출은 같은 배치 ID와 결과 파일을 반환했고 새 시도 기록이 생기지 않았다. 같은 승인 계획의 다음 회차는 별도 ID와 새 시도 두 건을 기록했다. [첫 회차](../artifacts/metadata/step10-verification-0.1.0/runtime-slot0.log) · [중복 호출](../artifacts/metadata/step10-verification-0.1.0/runtime-duplicate.log) · [다음 회차](../artifacts/metadata/step10-verification-0.1.0/runtime-slot1.log) |
| 진행 상태, 실행 증거와 회차별 보고서 보존 | **확인.** 로컬 자식 실행 중 상위 프로세스를 강제 종료해 호출 예약, 증거 시작점, 완전한 줄 단위의 부분 stdout과 재개 차단을 확인했다. 처리 가능한 중단에서는 이전 결과와 케이스 체크포인트가 보존됐다. [강제 종료 증거 디렉터리](../artifacts/s10-final/test_hard_stop_preserves_partial_evidence_and_blocks_resume/artifacts) |
| 승인 계획·입력·기대값·Runtime 설정 확인 및 남은 케이스만 재개 | **확인.** 승인 계약 회귀 테스트와 등록 후 Runtime 설정 변경 차단이 통과했다. 로컬 자식 프로세스 통합 시험에서 완료 케이스를 재사용하고 남은 한 케이스만 호출했다. 확정 종료와 종료 이벤트가 관측된 타임아웃은 기존 정책으로 재시도했고 새 `run_id`와 이전 시도 링크를 확인했다. [남은 케이스 재개 증거](../artifacts/s10-final/test_resume_continues_only_remaining_case/artifacts) · [연결된 재시도 증거](../artifacts/s10-final/test_resume_reuses_case_and_links_retry_for_confirmed_terminal_turn/artifacts) |
| 미확정 종료 또는 모델 처리 시 재개 차단 | **확인.** 강제 종료 후 자식 종료 근거가 없는 경우와, 자식은 정리됐으나 Runtime 종료 이벤트가 없는 타임아웃을 각각 검증했다. 두 경우 모두 재개 시 새 모델 호출을 차단했다. [미확정 요청 증거](../artifacts/s10-final/test_timeout_without_remote_completion_blocks_resume/artifacts) |
| 시간·토큰·비용의 배치 단위 제어 | **확인.** 시간 예산과 정리 시간을 공유하고, 이미 경과한 시간 때문에 재개가 차단되는 상태와 Judge 로컬 작업자 타임아웃을 확인했다. 로컬 Runtime 20 토큰과 모의 Judge 5 토큰을 통합 보고서에 집계하고 후속 Judge를 차단했다. 관측 한도 도달·초과와 재개 전후 사용량 유지도 통과했다. [공유 예산 시험 증거](../artifacts/s10-final/test_unified_evaluation_shares_runtime_budget/artifacts) |
| 가격·사용량 결측과 제공자 강제 상한 | **차단 동작 확인.** 사용량 결측은 `NOT_OBSERVABLE`로 기록되고 유한 관측 한도가 설정된 경우 후속 호출이 차단됐다. 가격 근거가 없는 비용 제한과 제공자 전체 호출 상한이 없는 강제 토큰 제한은 `BLOCKED`다. 실서비스 가격과 강제 상한은 `NOT_OBSERVABLE`이다. [결측 시험 증거](../artifacts/s10-final/test_missing_usage_price_and_hard_limit/artifacts) |
| 원본, 승인 기대값과 자격증명 보호 | **확인.** 저장소 원본·작업 Skill·데이터셋·fixture 15개와 승인 실행 복사본의 원본·데이터셋·계획 등 9개에서 SHA-256 변경 0건. 승인한 두 케이스의 기대값 개별 지문도 일치했다. 증거 파일 898개에서 구성된 자격증명 값과 테스트용 식별 문자열 일치 0건, 읽기 실패 0건. [파일 해시 비교](../artifacts/metadata/step10-verification-0.1.0/integrity-final.json) · [승인 기대값 비교](../artifacts/metadata/step10-verification-0.1.0/approved-expectations.json) · [자격증명 값 검색](../artifacts/metadata/step10-verification-0.1.0/secret-scan.json) |
| 전체 단위·통합 시험 | **112개 통과.** `python -B -m unittest discover -s tests -v` 종료 0. [전체 로그](../artifacts/metadata/step10-verification-0.1.0/unittest-verified.log) |

## 실제 모델과 시험 대역

| 실행 종류 | 관측 결과 |
| --- | --- |
| 실제 Codex Runtime · 고정 CLI `0.174.0` | 기존 승인 계획을 바이트 그대로 복사한 환경에서 Prompt Coach 정상·경계 케이스를 두 회차 실행했다. 4건 모두 Runtime `PASS`였다. 입력 62,090 토큰과 출력 832 토큰을 관측했다. 입력에 포함된 캐시 입력은 12,347 토큰이었다. 비용은 `NOT_OBSERVABLE`이다. 실제 모델 실행 후 추가한 시도별 사전 점검 참조와 Judge 연결은 로컬 통합 시험에서 검증했다. [회차 0](../artifacts/metadata/step10-verification-0.1.0/live/artifacts/metadata/batch-f9aa5047985de0a70daed929f3f0e3cc/batch.json) · [회차 1](../artifacts/metadata/step10-verification-0.1.0/live/artifacts/metadata/batch-06d29668022732c93a21219a8d8697ef/batch.json) · [실행 ID 및 중복 확인](../artifacts/metadata/step10-verification-0.1.0/runtime-summary.json) |
| 제한된 셸에서의 Runtime 시도 | `BLOCKED`. 전용 QA 홈 SQLite 상태를 열 수 없어 초기 사전 점검에서 차단됐다. 모델 호출 0건이다. 별도 허용된 실행에서 위의 실제 Runtime 증거를 수집했다. [첫 시도](../artifacts/metadata/step10-verification-0.1.0/live-slot0.log) · [사전 점검](../artifacts/metadata/step10-verification-0.1.0/live/artifacts/metadata/revision-ed1a8b9599324b108f214a4e7b8fb8c5/preflight.json) |
| 로컬 자식 프로세스, 모의 Judge 및 HTTP | OS 잠금, 강제 종료, 확인된 종료와 타임아웃은 로컬 프로세스로 검증했다. 독립 Judge 사용량, 결과 재사용과 통합 판정은 모의 모델 결과로 검증했다. [단위·통합 로그](../artifacts/metadata/step10-verification-0.1.0/unittest-verified.log) |
| 실제 독립 LLM Judge | `BLOCKED`. `CODEX_API_KEY`가 없어 실모델 시험 1건을 건너뛰었다. 실모델 판정과 청구는 `NOT_OBSERVABLE`이다. [실모델 시험 로그](../artifacts/metadata/step10-verification-0.1.0/live-judge.log) |
| ChatGPT Host QA | `NOT_OBSERVABLE`. 이 검증의 실행 경로는 Codex Runtime이다. |

## 남은 제약

- 예약 기록과 잠금은 동일 체크아웃의 지속 스토리지를 사용한다. 워커는 재시작할 때 현재 회차를 처리하며, 놓친 회차는 운영자가 슬롯을 지정해 실행할 수 있다.
- 종료 근거가 비어 있는 호출 예약은 유지된다. 현재 Runtime과 Judge는 공급자 측 사용량 또는 취소를 사후 확인하는 인터페이스를 제공하지 않는다.
- 시간 제한은 로컬 호출의 실행 허용과 대기를 제어한다. 종료 확인, 증거 저장 및 정리는 추가 시간이 걸릴 수 있다. 관측 토큰 한도에는 마지막 허용 호출의 초과 가능성이 있다. 강제 토큰·비용 한도는 전체 호출 상한을 확인할 수 있을 때까지 차단된다.
- 구성된 자격증명 리터럴과 fixture 문자열이 검색 범위다. 외부 서비스 로그와 정형화되지 않은 비밀값은 `NOT_OBSERVABLE`이다.
- 운영 배포 및 자동 수정은 수행하지 않았다. 예약 등록·실행·중지·재개 명령과 예산 예시는 [README](../README.md#scheduled-qa-and-recovery)에 있다.
