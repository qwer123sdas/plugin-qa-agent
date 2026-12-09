# STEP 6.5 결정적 검증·오류 분류·예산

**구현 및 통제 검증 `PASS`.** 설치된 Codex CLI로 실행한 smoke는 Windows QA 전용 홈 미설정으로 사전 점검에서 차단됐다.

## 선행 단계

- **6.1 완료.** 승인 계획의 입력·기대값 해시 검증과 버전이 있는 증거 참조를 코드에서 확인했다. 기존 테스트로 승인 계획과 변조 차단, 보존된 STEP 4·5 관측값 재생을 다시 검증했다. [6.1 계약](../docs/step6-1-contract.md) · [6.1 검증 기록](../artifacts/metadata/step6-1-verification/verification.json)
- **6.2·6.3 완료.** 등록 인벤토리와 로컬 초안 어댑터의 구현 및 검증 기록을 확인했다. [6.2 등록](step6-2-registration.md) · [6.3 초안](step6-3-draft-generation.md)
- **6.4 완료.** 실행 예약과 종료 체크포인트, 시도 ID, 증거 인덱스, 종료 미확인 시 후속 실행 차단을 확인했다. 구현 전 회귀 테스트 70개가 통과했다. [6.4 보고서](step6-4-execution-evidence.md) · [구현 전 테스트 로그](../artifacts/metadata/step6-5-verification/baseline.log)

## 변경 파일

| 파일 | 변경 |
| --- | --- |
| `runners/qa_evidence.py`, `runners/contracts.py`, `runners/historical.py` | 실행·환경·주입·응답·무결성 판정에 trace 스키마, Markdown 제목 순서와 개수, JSON 스키마, 금지 도구 조건을 연결했다. 보존 기록에서 새 축에 해당하는 값이 없으면 `NOT_OBSERVABLE`로 읽는다. |
| `run_qa.py`, `runners/budget.py`, `runners/preflight.py`, `runners/codex_runner.py` | 기존 러너에 설정 검증, 버전·사전 점검·모델 제한, 배치 잔여 시간과 정리 여유를 적용했다. |
| `runners/batch.py`, `runners/attempt_evidence.py` | 케이스·실행 시도 상한, 오류 범주, 최초 실패 ID와 회복 여부, 예산 차단 기록을 연결했다. Plugin 기능 실패를 시도별 판정에서 집계했다. |
| `tests/test_step65.py`, `tests/test_attempt_evidence.py`, `tests/runtime_fixture.py` | 통제 조건에 대한 회귀 검증을 추가하고 로컬 app-server와 OTLP fixture를 공유했다. 기존 회귀 테스트의 기대값을 유지했다. |
| `README.md`, `.gitignore`, 이 보고서 | 실행 방식과 결과를 기록했다. |

## 실행 명령과 결과

| 명령 | 종료 코드 | 결과 |
| --- | --- | --- |
| `python -B -m unittest discover -s tests -v` | `0` | 기존 회귀 70개와 STEP 6.5 검증 11개, 총 81개 통과 |
| `python -B run_qa.py --target prompt-coach --mode smoke` | `1` | 설치된 CLI `0.174.0` 확인. Windows QA 전용 홈 미설정으로 `BLOCKED` 1건, 실행 시작 0회 |
| `git diff --check` | `0` | 공백 오류 0건 |
| 보호 대상 SHA-256 재검사 | `0` | 원본 Plugin, Workspace Skill, 데이터셋·기대값, 기존 fixture·보고서·실행 증거 1,504개 중 변경 0개, 누락 0개 |

[전체 테스트 로그](../artifacts/metadata/step6-5-verification/verification-final.log) · [시도별 검증 증거](../artifacts/metadata/step6-5-verification/verification-final.json) · [설치 CLI smoke 배치](../artifacts/metadata/batch-79bd207cf5e24957b4b95ff7354d4628/batch.json) · [무결성 재검사](../artifacts/metadata/step6-5-verification/protected-after.json)

## 완료 기준

통제 검증은 Windows 자식 프로세스와 로컬 OTLP 수집기를 실행했다. 401 및 연결 재설정 진단은 fixture 자식이 stdout으로 전달했다. 최초 검증에서 응답 파일 줄바꿈 차이, fixture 경로 중복, 루프백 연결 재설정이 관측됐다. Windows 줄바꿈 비교를 보완하고 검증 경로를 분리했다. 후속 전체 실행에서 STEP 6.4의 인덱스 저장 장애 테스트에 예상 밖 자식 종료 코드 1이 한 차례 관측됐다. 두 단계의 fixture가 루프백 연결 재설정 시 제한된 재시도를 공유하도록 했다. [최초 검증 로그](../artifacts/metadata/step6-5-verification/step65-first.log) · [후속 전체 실행 로그](../artifacts/metadata/step6-5-verification/verified.log)

| 기준 | 관측 결과 |
| --- | --- |
| 주입 성공 후 타임아웃 | 주입 `PASS`, 응답 `NOT_OBSERVABLE`, 실행 `timeout`, 최종 `BLOCKED`. 모델 단계에 2초 한도를 적용했다. |
| 상충하는 주입 신호 | `explicit/ok`와 `explicit/error`를 모두 보존했다. CLI 종료 코드가 0이어도 `SKILL_INJECTION_CONFLICT / INCONCLUSIVE`였다. |
| HTTP 401 | `AUTH / BLOCKED`. 실행 1회 뒤 같은 배치의 후속 케이스도 차단했다. |
| 일시적 네트워크 오류 | 최초 `NETWORK / BLOCKED`. 종료 확인 후 새 ID의 재시도가 `PASS`였다. `first_failure_run_id`, 직전 ID 및 `recovered: true`를 확인했고 최초 증거의 바이트는 동일했다. |
| PowerShell 초기화 오류 | 필수는 `POWERSHELL_INIT / BLOCKED`, 선택은 환경 `DEGRADED` 및 경고와 함께 QA `PASS`였다. |
| 손상된 stdout | 자식 종료 코드 0, QA `TRACE_SCHEMA / ERROR`, 배치 종료 코드 2. 잘못된 4·5번째 행과 원시 stdout을 보존했다. |
| 예산 소진 | 사전 점검 1초, 잔여 배치 시간 0초, 케이스 상한 1건, 실행 상한 1회 조건에서 각각 `BUDGET_EXHAUSTED`를 기록했다. 실행 상한 소진으로 중단한 재시도 레코드는 최초 시도에 연결됐다. |
| 구조·스키마 및 기능 집계 | 제목 순서·개수 위반과 정수 자리의 JSON 불리언을 각각 `FAIL`로 판정했다. 정상 구조와 스키마는 `PASS`였다. 호스트·수집 장애의 Plugin 기능 실패 집계는 0건이었다. 비용은 `NOT_OBSERVABLE`로 기록했다. |

## 남은 차단 항목

현재 실행 환경에는 `PLUGIN_QA_WINDOWS_CODEX_HOME`과 `CODEX_API_KEY`가 설정돼 있지 않다. 실제 smoke에서 전용 Windows QA 홈 설정이 차단 원인으로 기록됐고 인증 확인과 모델 호출에 도달하지 않았다. 신규 모델 응답·직접 주입과 ChatGPT Host QA는 미검증이다. 배치 시간 한도는 새 실행 승인과 하위 프로세스 대기에 적용한다. 종료와 증거 보존을 위해 OS·파일 작업이 경과 시간을 초과할 수 있다. 토큰은 CLI에서 관측한 값만 합산한다.
