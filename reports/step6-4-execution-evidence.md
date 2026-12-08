# STEP 6.4 실행 프로필·증거 인덱스·복구 검증

**최종 판정 `PASS`**. STEP 6.4의 로컬 완료 기준을 모두 충족했다.

## 착수 조건

| 단계 | 판단과 근거 |
| --- | --- |
| 6.1 | 완료. 승인 계획의 고정 해시와 실행 직전 재확인, 버전이 있는 증거 참조, 보존된 STEP 4·5 실행 재생을 코드와 테스트에서 확인했다. 기존 검증에서 정상 동결은 `0`, 변조 계획 거부는 `2`였다. |
| 6.2 | 완료. 공통 매니페스트 검사와 로컬 인벤토리 코드, 두 대상의 정상 등록, 경로 이탈·링크·깨진 참조·변조 거부 기록을 확인했다. |
| 6.3 | 완료. 검증된 출처·기대값에 연결하는 로컬 초안 어댑터와 필수 커버리지 검사, 오류·중단·미승인 초안의 동결 및 실행 거부 기록을 확인했다. |

구현 전 전체 테스트 61개가 종료 코드 `0`으로 통과했다. STEP 6.4의 직접 선행 조건은 6.1이며 로컬 착수 차단은 없었다. [6.1 계약](../docs/step6-1-contract.md) · [6.1 검증](../artifacts/metadata/step6-1-verification/verification.json) · [6.2 등록](step6-2-registration.md) · [6.3 초안](step6-3-draft-generation.md)

## 변경 파일

| 파일 | 목적 |
| --- | --- |
| `runners/attempt_evidence.py`, `runners/historical.py` | 실행 프로필과 인덱스를 생성하고 STEP 6.1의 `EvidenceRef` 구현을 재사용한다. |
| `runners/recovery.py`, `runners/codex_runner.py`, `runners/integrity.py` | 실행 예약과 종료 확인 기록을 보존한다. 같은 증거 루트의 후속 실행은 종료 확인 기록을 검사한다. Windows에서는 부모 종료와 Job Object의 활성 프로세스 수를 확인한다. |
| `runners/preflight.py`, `runners/batch.py` | 사전 점검의 Skill 탐색, 시도별 증거와 판정, 최초 실행과 직전 실행 ID를 배치에 연결한다. 자동 재시도는 기존 데이터셋의 timeout 정책을 적용한다. |
| `tests/test_attempt_evidence.py` | 실제 로컬 자식 프로세스, 루프백 OTLP, 저장 오류 주입, 인터럽트와 강제 종료를 검증한다. |
| `README.md`, `.gitignore`, 이 보고서 | 사용법과 검증 결과를 기록하고 보고서의 추적을 허용한다. |

stdout·stderr·JSONL·응답·텔레메트리 및 무결성 파일은 기존 경로에 저장된다. `run-profile.json`은 요청된 설정과 지문을, `evidence-index.json`은 실행 결과와 아티팩트 경로·해시·길이·수집 상태를 기록한다. 사전 점검 탐색, 스테이징 무결성 및 같은 시도의 직접 주입은 각각 관측한 근거를 참조한다. 실행 전 `evidence-start.json`은 강제 종료로 최종 인덱스를 만들 수 없을 때에도 예약 시점과 예상 증거 경로를 남긴다.

## 검증 명령

| 명령 | 종료 코드 | 결과 |
| --- | --- | --- |
| `python -B -m unittest discover -s tests -p test_attempt_evidence.py -v` | `0` | STEP 6.4 전용 9개 통과 |
| `python -B -m unittest discover -s tests -v` | `0` | 전체 70개 통과. 기존 61개와 보존된 STEP 4·5 재생 포함 |
| `git diff --check` | `0` | 공백 오류 0건 |
| 설치된 Codex CLI의 `--version` | `0` | `codex-cli 0.174.0` |

실제 argv와 stdout·stderr, 시도별 결과는 검증 JSON에 연결했다. 초기 검증에서 Windows 긴 경로, 강제 종료 fixture의 작업자 종료 대기, 루프백 연결 오류가 각각 관측됐다. fixture 디렉터리 이름을 줄이고, Windows 작업자 프로세스 핸들로 종료를 기다리며, 루프백에 직접 연결하도록 수정했다. 이전 시도의 로그와 증거도 보관했다. [최종 검증 JSON](../artifacts/metadata/step6-4-verification-204a4c4ef7b94184b3b4a7615c6575be/verification-final.json) · [초기 검증 로그](../artifacts/metadata/step6-4-verification-204a4c4ef7b94184b3b4a7615c6575be/logs/step64.stderr.log)

## 완료 기준별 검증

| 기준 | 기대 결과 | 실제 관측 |
| --- | --- | --- |
| 실행 프로필과 증거 경로 연결 | 동일 실행 ID, 필수 파일의 경로·해시·크기 확인 | 정상 fixture의 자식 `0`, 배치 `0`, QA `PASS`. 기록된 모든 참조의 바이트를 다시 읽고 SHA-256·크기를 대조했다. 탐색과 주입은 각각 `PASS`였다. |
| 부분 JSONL | 원시 스트림과 유효 이벤트 유지, 실행 성공의 QA 집계 차단 | 자식 `0`, 배치 `2`, QA `ERROR`. 잘린 4번째 행을 stdout에 남기고 유효 이벤트 3행을 보존했다. trace 수집 상태 `partial`. |
| 산출물 저장 오류 | 저장 오류 판정 및 확보된 파일 보존 | 응답을 5바이트 쓴 뒤 오류를 주입했다. 자식 `0`, 배치 `2`, QA `ERROR`. 응답은 `partial`, stdout·stderr·trace·텔레메트리·종료 무결성 기록은 `present`였다. |
| 인덱스 저장 오류 | 기존 실행 ID와 확보 증거를 유지하고 실패로 집계 | 자식 `0`, 배치 `2`, QA `ERROR`. 같은 ID의 시작 인덱스와 종료 무결성 기록을 유지했다. |
| 타임아웃과 종료 확인 후 재시도 | 최초 실행 보존, 신규 ID와 최초·직전 ID 연결 | 첫 시도 자식 `1`, `timeout / BLOCKED`, 종료 확인 `true`. 두 번째 시도 자식 `0`, QA `PASS`, 배치 `0`. 최초 출력·종료 기록·인덱스 바이트가 재시도 전후 동일했다. |
| 종료 미확인 | 해당 케이스의 재시도, 뒤 케이스, 같은 루트의 다음 배치 차단 | 종료 확인을 실패하도록 통제하자 시도는 1건에 그쳤다. 뒤 케이스와 다시 시작한 배치 모두 `BLOCKED`였고 새 배치의 사전 점검 기록에 최초 실행 ID가 남았다. |
| 인터럽트와 강제 종료 | 관측된 종료·스트림을 남기고, 종료 증거가 없는 경우 후속 실행 차단 | 인터럽트는 자식 `1`, 배치 `130`이며 종료 체크포인트와 부분 스트림을 남겼다. 실행 조정기를 강제 종료한 경우 예약·시작 인덱스·시작 체크포인트를 보존했고 다음 배치는 `1 / BLOCKED`였다. |
| 주입 없는 CLI 성공 | CLI `0`이어도 `PASS` 집계 0건 | 자식 `0`, 배치 `1`, QA `INCONCLUSIVE`. 응답 일치는 `PASS`, 텔레메트리는 `missing`, 주입 관측은 `NOT_OBSERVABLE`이었다. |
| 원본 및 기존 증거 무결성 | 구현 전 보호 파일의 SHA-256이 동일 | 원본 Plugin, Workspace Skill, 데이터셋·기대값, fixture 입력, 기존 실행 증거 및 원본 메타데이터 693개. 변경 0개, 누락 0개. |

이 단계의 장애·재시도 검증은 Windows 로컬 fixture로 수행했다. 설치된 Codex CLI는 버전을 확인했다. 신규 Codex 모델 턴과 그 턴의 직접 주입, 실제 계정 앱 노출, ChatGPT Host QA는 미검증이다. 강제 종료로 종료 확인 레코드가 남지 않은 실행은 해당 증거 루트에서 차단 상태를 유지한다.
