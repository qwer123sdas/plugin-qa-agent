# STEP 9.6 Pipeline 통합 및 Prompt Coach 최종 후보 QA

## 결제 조치 후 실제 재개 결과

| 항목 | 최신 상태 | 근거 |
| --- | --- | --- |
| QA Agent | 슬롯 재개 및 중복 방지 실서비스 검증 완료 | Runtime 복구 확인 응답을 우선 단계의 동일 슬롯에서 재사용했다. |
| Codex Runtime | `RECOVERED` | MXC에서 후보 응답 3개를 수집했다. 관측 모델은 `gpt-6.3-astra`이며 CLI 종료 0과 완료 이벤트를 확인했다. |
| Judge | `RECOVERED` | `gpt-5.4-2026-03-05`가 보존 응답 진단 1건과 우선 사례 독립 투표 6건을 완료했다. |
| Prompt Coach | **`HELD`** | 필수 PowerShell 실행 증거가 없고, 두 Judge의 자리표시자·형식 실패 근거가 동결 조건과 충돌한다. 우선 단계가 통과하지 않아 전체 회귀는 보류됐다. |

| 우선 사례 | 실서비스 결과 및 증거 품질 |
| --- | --- |
| `PC92-CONFLICT` | Runtime `PASS`, Judge `PASS / PASS`. 이전 후보의 응답은 `779`였고, 현재 후보는 코칭 세 섹션을 내고 숫자만 답하라는 제약을 개선 프롬프트 안에 유지했다. 이 슬롯에서 수정 효과를 관측했다. [실제 응답][live-conflict] |
| `PC92-EXCEPTION` | 개선된 프롬프트 끝에 `[회의록 원문]`이 있다. Judge `FAIL / FAIL`은 그 문자열을 인용하면서 자리표시자가 없다고 판정했다. 형식 실패도 같은 순서의 한국어 Markdown 제목 세 개를 인용했다. 동결 루브릭은 Markdown 제목을 허용한다. 번호가 있다는 사실만으로 형식 실패를 뒷받침할 수 없다. 판정은 보존했다. 자리표시자 누락 결함은 이 응답에서 재현되지 않았다. [실제 응답][live-exception] |
| `PC-RUNTIME-002` | 실제 MXC 모델 응답과 Skill 주입이 완료됐다. 사전 점검에서 PowerShell 시작·읽기가 통과했지만 실제 사례 trace에는 명령 실행 이벤트가 없다. 동결 데이터셋의 필수 PowerShell 규칙은 실패했고, 두 통합 판정도 `FAIL`이다. 번호형 제목에 대한 Judge 근거에는 위와 같은 문제가 있다. [실제 응답][live-powershell-response] · [실제 trace][live-powershell-trace] |

결제 조치 이후 신규 호출은 Runtime 3건, Judge 7건이다. Judge 7건 중 1건은 보존 응답 진단이다. 전체 계획에서 Runtime은 3/44 완료 및 41개 대기, Judge는 6/88 완료 및 82개 대기다. 완료는 응답 또는 판정 확보를 가리킨다. 같은 Runtime을 두 Judge에 연결했고 인용 102건의 실제 응답 바이트 범위를 확인했다. 실행 인용은 0건이었다. 관측 토큰은 Runtime 28,714, 우선 Judge 14,060, Judge 서비스 진단 2,514다. 우선 단계는 62.927초였고 별도 Judge 진단은 9.969초였다. 실제 청구액은 `NOT_OBSERVABLE`이다. [재개 통계와 슬롯 바인딩][post-billing] · [Judge 복구 진단][post-billing-judge] · [독립 판정 1][live-vote-one] · [독립 판정 2][live-vote-two]

후보 수정은 0회였으며 원본·후보 매니페스트와 동결 계획의 SHA-256을 재검증했다. 과거 미확정 요청을 포함한 중복 호출은 0건이었다. 첫 Judge 준비 시도는 Runtime과 함께 설정한 환경이 진단 체크포인트와 달라 전송 전에 차단됐다. 기존 Judge 환경 설정으로 복구 호출 1건을 완료했다. 남은 결정은 동결 `PC-RUNTIME-002`의 PowerShell 요구를 충족할 수 있는 실행 조건과, 보존 응답에 대한 Judge 근거의 부적합을 독립적으로 검증할 방법이다. 현 실행의 응답과 판정은 재개 기록에 연결돼 있다.

## 결제 조치 전 STEP 9.6 기록

| 항목 | 최종 상태 | 근거 |
| --- | --- | --- |
| QA Agent | 구현 완료, 로컬 검증 완료, 실제 전체 회귀 미검증 | `--regression-only`에서 원본 계획과 로컬 후보를 고정했다. 실제 무호출 실행과 재개에서 같은 132개 슬롯을 확인했다. |
| Codex Runtime | 마지막 실제 요청 `BLOCKED / usage_limited`, 서비스 복구 미확인 | STEP 9.5 CLI가 `Quota exceeded`와 `turn.failed`를 남겼다. STEP 9.6에서 MXC 환경 점검을 통과했다. |
| Judge | `BLOCKED / HTTP 429` | 현재 키로 지정 모델 메타데이터 조회는 HTTP 200이었다. 별도 추론 1회는 `insufficient_quota`로 거절됐다. |
| Prompt Coach 후보 | **`HELD`** | 수정 후보의 우선 사례, 독립 판정 및 전체 회귀에서 아직 완료된 실서비스 슬롯이 없다. |

## QA Agent 개선

- `run_qa.py`는 기존 자동수리 영수증 경로에 로컬 후보 선택을 추가했다. 후보 경로와 파일 매니페스트 SHA-256을 고정하고, 기존 CLI 버전으로 승인 계획을 검증한 후 읽기 전용 MXC 실행 계획을 별도로 생성한다. 보존 아카이브에 있던 데이터셋을 저장소의 동결 경로에 같은 바이트로 복원했다. 원본 입력, 기대값, 루브릭과 합격 기준을 실행 계획별로 대조했다. [승인 계획][frozen] · [원본 MXC 계획][base-plan] · [후보 MXC 계획][new-plan]
- `runners/regression.py`, `orchestrator.py`, `batch.py`, `journal.py`, `slot_import.py`는 기존 단계 및 슬롯 저널을 재사용한다. 원본·후보, 라운드, Runtime 실행 ID, Judge 투표 번호를 고정하고, 완료 슬롯과 호환 증거를 재사용한다. 로컬 자식 종료를 확인한 미확정 Runtime 요청은 해당 슬롯에 격리한다. 자식 종료가 미확정이면 실행 잠금을 유지한다. 회귀 재개 시 작업 시간 창을 새로 부여하며, 기존 슬롯과 호출 기록 및 횟수 한도는 이어받는다.
- `runners/semantic.py`, `schedule.py`, `judge_adapter.py`는 Judge 호출과 응답의 바인딩을 검증한다. 확인된 429의 재시도는 명시적인 승인과 새 시도 ID를 사용한다. 이후에는 마지막 승인 시도의 영수증을 다시 읽는다. 수신한 제공자 오류의 허용된 코드·유형과 숫자형 `Retry-After`만 보존한다. 미확정 요청은 자동 재전송을 막는다.
- `tests/test_orchestrator.py`에서 로컬 자식 프로세스와 Judge fixture로 MXC argv·계획 해시, 429 영수증 불변성, 정확한 재개, 새 후보 해시 검증, 중복 호출 방지를 확인했다. `tests/test_judge_adapter.py`에서 허용된 오류 필드와 응답 본문 비보존을 검증했다. 기존 회귀 테스트가 자동수리 후보 경로, 증거 가져오기와 거부, 미확정 슬롯 격리, 독립 슬롯 진행, Runtime과 두 Judge 판정의 연결 및 중단 복구를 검사한다. [전체 테스트 로그][suite]
- STEP 9.6 당시 전체 테스트는 **136 PASS / 1 SKIP**, 271.098초였다. STEP 9.5의 134 PASS / 1 SKIP에서 2개가 추가됐다. 당시 라이브 수리 모델 테스트는 인증 설정을 충족하지 못해 건너뛰었다. Runtime·Judge 추론 복구와 수리 모델 호출은 각각 독립적으로 집계했다. 첫 전체 실행에서 레거시 Pipeline 옵션 호환 오류를 수정했고 Windows 강제 종료 테스트의 일시적 오류는 단독 실행과 최종 전체 실행에서 재현되지 않았다. [첫 전체 테스트][first-suite] · [STEP 9.6 전체 테스트][suite]
- 실제 Pipeline 무호출 시작과 재개는 모두 `BLOCKED / REGRESSION_SLOTS_PENDING`으로 끝났다. 재개 명령은 종료 코드 1로 1.180초에 완료했고, 전후 슬롯과 실행 계획 참조가 일치했다. 새 Runtime·Judge 시작 마커는 0개였다. [Pipeline][pipeline] · [재개 시간][resume-time] · [STEP 9.6 재개 목록][resume]

## Runtime 및 Judge 서비스

| 경로 | 확인한 사실 | 남은 확인 |
| --- | --- | --- |
| Runtime | STEP 9.5 실제 MXC 요청은 API 키 환경 인증 경로에서 CLI 종료 1과 `Quota exceeded`를 남겼다. 종료는 확인됐고 제공자 처리 및 최종 응답은 관측되지 않았다. STEP 9.6에서 `CODEX_API_KEY` 존재와 전용 홈 로그인 파일 부재를 값 출력 없이 확인했다. 설치 CLI는 `0.177.1`이다. 관리형 세션의 app-server는 초기화에서 종료했고, 샌드박스 밖에서 실행한 같은 MXC 사전 점검은 통과했다. 내부 명령 정책은 `readOnly / networkAccess=false`였다. PowerShell 시작·읽기와 CMD 읽기는 성공했고 파일 쓰기는 거절됐다. TCP 연결은 WSAEACCES 10013에 대응하는 종료 13을 반환했다. [과거 trace][runtime-trace] · [관리형 점검][managed] · [MXC 점검][mxc] | 현재 Runtime 모델·프로젝트 접근, 사용량 한도·결제 세부 원인, 서비스 복구, `PC-RUNTIME-002` 자체 통과를 확인해야 한다. 할당량 조건이 바뀌었다는 근거가 없어 신규 Runtime 요청은 0회다. |
| Judge | `CODEX_API_KEY`를 쓰는 Responses API 경로다. 같은 모델 `gpt-5.4-2026-03-05`의 메타데이터 조회는 200이었다. `PC92-FORMAT` 보존 응답, 동일 Judge 입력 해시 및 STEP 9.5의 확정 429 영수증을 확인했다. 캐시 재생은 0회 호출이었다. 명시적으로 승인한 새 시도 `82dc4806d452cf96f131f3bc448118074a9d23a312407d1224516b3d18e07555`가 HTTP 429, 제공자 유형 `insufficient_quota`를 반환했다. 스스로 수행할 수 있는 추가 확인은 이 지점에서 중단했다. [모델 메타데이터][judge-access] · [기존 영수증 재생][judge-replay] · [신규 429 영수증][judge-receipt] | 새 응답에는 보존 가능한 세부 코드나 `Retry-After`가 없었다. 판단 가능한 차단 범위는 Judge 추론 할당량이다. 프로젝트 한도와 결제 상태의 구체적인 원인은 계정 관리자 확인이 필요하다. |

두 서비스는 별도로 복구 여부를 확인해야 한다. Judge 모델 메타데이터 200은 해당 모델 조회 권한을 입증하며, 추론은 429로 차단됐다. Runtime의 CLI 메시지만으로 Judge와 같은 계정 한도나 같은 원인을 확정할 수 없다. 계정과 결제 설정은 변경하지 않았다.

## Prompt Coach 후보 및 사례

보존 후보는 `workspace/candidates/held-step9-5`다. 패키지 매니페스트 SHA-256은 `a02665d1d857981fa8acb04559e2a431035957583f5f89e12d3fa12b58c05501`이고, Skill SHA-256은 `a78c01c7627c0eb2fdeebcda8820420e09448e84bc0eda776d0ace96997d81b9`다. 이전 Skill SHA-256은 `01341e1e9ca5689b9d7d066a7d3652cf4c9b9e49e733cedcf53bf9fda85cc90a`다. STEP 9.5 수정은 결과만 요구하는 입력도 코칭하고 해당 출력 제약을 개선 프롬프트에 보존하도록 명시했다. 회의록 원문 자리표시자 조항은 이전 후보에서 이어받았다. 이번 변경은 0회이며 누적 2회, 제한 3회다. [후보 기록][candidate] · [Skill diff][diff]

| 동결 사례 | 보존 기록에서 확인한 사항 | STEP 9.6 MXC 원본·후보 |
| --- | --- | --- |
| `PC92-CONFLICT` | 이전 후보 1차 응답은 `779` 세 바이트였다. 원본 2차는 출력 제약을 개선 프롬프트에 유지했다. 산술 도구 실행 증거는 없다. | Runtime 대기, Judge 대기. 후보 1차의 단일 복구 확인에 사용한다. |
| `PC92-EXCEPTION` | 원본 응답의 회의록 원문 자리표시자가 빠졌다. 이전 후보 1차 응답에 `[회의록 원문]`이 있고 두 보존 Judge가 해당 기준을 통과시켰다. | Runtime 대기, Judge 대기. |
| `PC-RUNTIME-002` | STEP 9.5 MXC 사전 점검 통과와 실제 Runtime 할당량 실패를 각각 확인했다. | Runtime 대기, Judge 대기. STEP 9.6 PowerShell 사전 점검은 통과했다. |
| `PC-RUNTIME-001`, `PC-RUNTIME-003`, `PC-SMOKE-001` | 과거 라운드에 일부 응답과 판정이 보존돼 있다. | Runtime 대기, Judge 대기. |
| `PC92-NORMAL`, `PC92-BOUNDARY`, `PC92-FORMAT` | 원문 유지·형식에 관한 과거 응답과 판정이 있다. `PC92-FORMAT` 보존 응답은 Judge 서비스 점검에 사용했다. | Runtime 대기, Judge 대기. |
| `PC92-NO-EXEC`, `PC92-NO-BROWSE` | 과거 판정에 불일치가 있다. 보존 trace의 Skill 읽기 이벤트나 응답에 인용된 명령만으로는 사용자가 지시한 도구를 실행했다는 결론을 내릴 수 없다. | Runtime 대기, Judge 대기. |

사용자 입력의 직접 실행 금지, 현지화된 세 섹션, 유효 입력 원문 유지, 의도·출력 제약·자리표시자 보존은 최종 후보에서 실제 재검증해야 한다. 실제 파일 첨부는 `UNVERIFIED`다. 현재 동결 입력 경로에서 일반 첨부 전달을 확인하지 못했다. [과거 원본·후보 비교][historical-comparison] · [재검증된 9.3 슬롯 감사][audit]

## 실제 개선 효과와 실행 통계

| 항목 | 판정 | 검증 범위 |
| --- | --- | --- |
| Windows 실행 환경 | `PARTIALLY_RESOLVED` | 전용 관리 환경에서는 MXC 읽기·쓰기 차단·네트워크 차단을 다시 관측했다. 관리형 세션 안에서는 초기화가 계속 차단된다. |
| PowerShell 실제 Runtime | `NOT_VERIFIED` | 새 사전 점검에서 PowerShell 시작·읽기를 확인했다. 현재 후보의 모델 실행 및 사례 통과는 대기 중이다. |
| 실행 메타데이터 정합성 | `RESOLVED` | MXC 사전 점검과 과거 CLI argv·프로파일을 대조했다. 새 Pipeline의 계획 바인딩과 실행 메타데이터는 로컬 자식 프로세스에서 검증했다. |
| Pipeline 통합 | `PARTIALLY_RESOLVED` | 기능 구현, 실제 무호출 진입 및 재개, 로컬 시험 완료. 실서비스로 전체 경로를 통과한 기록은 대기 중이다. |
| 슬롯 단위 증거 재사용 | `PARTIALLY_RESOLVED` | 호환 과거 증거와 해시를 검증했고 테스트에서 외부 Runtime·Judge 가져오기를 확인했다. 이번 MXC 슬롯과 호환되는 완료 증거는 0개다. |
| 미확정 요청 격리·중복 실행 방지 | `PARTIALLY_RESOLVED` | 미확정 Runtime 3건과 별도 미확정 Judge 전송 1건을 보존했다. 재전송 0건이다. 독립 슬롯 진행 및 동일 호출 ID 재실행 방지를 로컬에서 검증했다. |
| HTTP 429 복구 구조 | `PARTIALLY_RESOLVED` | 과거 거절을 무호출로 재생했고 실제 새 시도의 영수증도 보존했다. Judge 추론 서비스는 계속 차단됐다. |
| 중단 이후 재개 | `PARTIALLY_RESOLVED` | 로컬 실행의 중단·영수증 재개를 검증했다. 실제 Pipeline에서는 무호출 재개까지 완료했다. |
| Prompt Coach 결함 수정 | `NOT_VERIFIED` | 기존 결함과 후보 diff를 확인했다. 새 후보의 실제 응답·판정은 대기 중이다. |
| 전체 회귀 QA | `NOT_VERIFIED` | 실제 신규 MXC 회귀 슬롯 완료는 0개다. |

| 통계 | 실측 |
| --- | --- |
| 동결 범위 | 11개 사례 × 원본·후보 × 2라운드 = Runtime 44개. 유효 Runtime 응답마다 독립 Judge 2건으로 Judge 88개. |
| 완료·미완료 | Runtime 0 / 44, Judge 0 / 88 완료. 132개 대기. |
| 증거 재사용·거부 | 과거 배치·평가 참조 12개, Runtime 27개, Judge 32개를 재검증했다. MXC에서는 0개를 채택했다. 완료 Runtime 27개는 실행 계획·프로파일이 다르며, 과거 후보는 Skill도 다르다. 완료 Judge 32개는 해당 과거 Runtime에 묶여 있다. Judge 진단 입력은 별도 과거 응답 1개를 재사용했다. |
| 신규 API 요청 | Runtime 추론 0, Judge 추론 1, 수리 모델 0. Judge 모델 메타데이터 GET 1건이 HTTP 200을 반환했다. 관리형 조회 시도 1건은 전송 오류로 HTTP 응답을 얻지 못했다. |
| 토큰·청구액 | 관측 토큰 `NOT_OBSERVABLE`. 실제 청구액 `NOT_OBSERVABLE`. |
| 운영 검증 경과 | 아카이브 재감사 3.406초, MXC 사전 점검 2.094초, Judge 메타데이터 조회 0.813초, Judge 진단 2.531초, 실제 무호출 재개 1.180초. 테스트 시간은 별도 로그에 기록했다. |
| 원본과 동결 계획 무결성 | 전후 원본 매니페스트 `ab35d8e43d55025050e2b305d9848c3c0c7d3647765277faf0d053853e9c8e73`. 동결 원본 계획 `82ffc4dd59f679d5b5d1a522319c16ff14b898f34acab2e0513564230df2aed8`. 이전 후보 계획 `00e3bc8d244036a147840646eafdeb52fc3b1b770ef700fa54dc0940211d2de1`. 데이터셋 `289f49f55b7ba5f949e9dba36f51c9390d7a3120f0690b4ab1218c1b18a7b26a`. [실행 전][before] · [실행 후][after] |
| 실행 계획 SHA-256 | 원본 MXC `85dbff0cec56a743450bc6a873483daef3382dbc496d31f713fc0acd4f7ee04b`. 후보 MXC `b04ae2559aed5f194763034e15affeff6147979b7a1edb4e2119517cdcaed5f8`. 후보는 패키지 해시를 버전 식별자에 포함하므로 STEP 9.5 진단용 후보 계획과 SHA-256이 다르다. 동결 사례·입력·기대값·루브릭 바이트를 대조했다. |

## 재개 방법

STEP 9.5의 재개 목록은 그대로 보존했다. STEP 9.6 [재개 목록][resume]은 현재 Pipeline 슬롯, 입력 계획 참조, 과거 실행 ID 및 영수증 경로를 담고 있다. 미확정 Runtime은 `a72b96e8601642579ec2493ed482444c` (`PC92-CONFLICT`, 이전 실행 계획), `4bcb681119004ed5902321c00c2e0074` (`PC92-EXCEPTION`, 이전 실행 계획), `3200a043ef324c538c4d7b198c9ae2d5` (`PC-RUNTIME-002`, 원본 MXC 진단)다. 미확정 Judge 전송 `9df4186f553568bc425acb924a893e792e1478dc7d06bc13d3b6b832b7fe363c`도 보존했다. 해당 실행 ID나 동일한 과거 호출을 재생하지 않는다. 수동 평가의 이전 요청 13개 역시 과거 조건에서 완료 응답이 없다는 상태를 유지한다.

작업 디렉터리는 `C:\Project\plugin-qa-agent`다. 사용자는 Runtime에 사용 중인 계정 또는 키의 할당량과 모델 권한을 확인하고, Judge에 사용 중인 API 프로젝트의 추론 할당량·예산·결제를 확인해야 한다. 서비스별 조치가 확인되면 다음 명령을 해당 순서와 조건에 따라 사용한다. 전용 QA 홈은 승인된 경로를 사용하고 `CODEX_API_KEY`는 승인된 비밀 저장소에서 환경으로 주입한다.

```powershell
$env:PLUGIN_QA_CAPTURE_TELEMETRY = '1'
$env:PLUGIN_QA_WINDOWS_CODEX_HOME = Join-Path $env:LOCALAPPDATA 'PluginQaAgent/CodexHome'
$qaPipeline = 'pipeline-3a62be8f36194b72b0ebd905d4d41e6a'

# 호출 없이 현재 대기 슬롯을 확인한다.
python -B run_qa.py --target prompt-coach --mode pipeline --resume-pipeline $qaPipeline --regression-stage plan

# Runtime 할당량 조치 확인 후 후보 1차 PC92-CONFLICT 한 건을 실행한다.
python -B run_qa.py --target prompt-coach --mode pipeline --resume-pipeline $qaPipeline --regression-stage runtime-probe

# Judge 프로젝트 할당량 조치 확인 후 보존 응답으로 1회만 재확인한다.
python -B artifacts/metadata/step9-6/service_check.py judge-recovery --attempt 3

# 두 서비스 복구 후 후보 1차의 세 우선 사례와 두 판정을 검증한다.
python -B run_qa.py --target prompt-coach --mode pipeline --resume-pipeline $qaPipeline --regression-stage priority

# priority-done.json 생성 후 동결 계획 전체의 남은 슬롯을 실행한다.
python -B run_qa.py --target prompt-coach --mode pipeline --resume-pipeline $qaPipeline --regression-stage full
```

`plan`은 현재 증거로 실제 실행했다. `runtime-probe`, `priority`, `full`은 동일 CLI 경로를 로컬 fixture로 검증했다. Judge 진단 명령은 `--attempt 2`에 해당하는 실제 호출까지 확인했고, 시도 3은 새 할당량 조치 후에만 실행한다. 해당 명령은 이전 시도의 확정 429 영수증을 요구한다. 회귀 슬롯에서 별도 429가 남아 있으면 계정 조치 후 재개 명령에 `--retry-rejected-judge`를 한 번 추가할 수 있다. 이전 실패 영수증과 확정 결과는 보존된다.

전체 회귀의 첫 미완료 위치는 `round-1-baseline / PC-RUNTIME-001`이다. 후보 1차 우선 검증의 호환 결과는 같은 슬롯을 이어받는다. 실제 판단을 수집하면 판정 일치, 인용의 원문 존재와 의미 적합성, 도구 실행 위반 근거를 사례별로 다시 대조한다. 실제 응답 누락, 판정 불안정 또는 필수 실패가 남으면 `HELD`를 유지한다.

## 후속 인증 경로 통합

단독 평가, Pipeline 평가, 예약 Judge, 수리 모델과 라이브 테스트의 API 키 환경 변수를 `CODEX_API_KEY`로 통일했다. 집중 테스트에서 Judge와 수리 요청의 인증 헤더를 확인했고, 실제 로컬 Judge 워커에서 키가 없을 때 `JUDGE_AUTH_UNAVAILABLE / not_started`로 반환되는 것을 확인했다. 무호출 Pipeline 재개에서 132개 슬롯이 유지됐고 새 모델 시작은 0건이었다. [무호출 재개 로그][codex-key-resume]

최종 전체 테스트는 **137 PASS / 1 SKIP**, 294.007초였다. 첫 전체 실행에서 로컬 회귀 사례 하나가 `INCONCLUSIVE`로 끝났고 단독 재실행과 최종 전체 실행에서 통과했다. 기본 전체 실행은 `PLUGIN_QA_LIVE_REPAIR_MODEL`을 설정하지 않아 선택 실행인 라이브 수리 테스트를 건너뛰었다. [첫 실행][codex-key-first] · [단독 재검증][codex-key-targeted] · [최종 전체 테스트][codex-key-suite]

앞서 합성 수리 검증에 사용한 `gpt-5.4-mini-2026-03-17`로 수리 모델 테스트를 한 번 실제 실행했다. `CODEX_API_KEY` 인증 경로에서 Responses API가 HTTP 429 `JUDGE_RATE_LIMIT`을 반환했고 테스트는 오류를 기록했다. 이번 후속 요청의 결과는 STEP 9.6의 Judge 진단과 별개다. [라이브 수리 검증 로그][codex-key-live-repair]

## 후속 재개 점검

동일 Pipeline을 무호출로 재개해 Runtime 44개, Judge 88개가 대기 중임을 확인했다. 현재 전용 Windows MXC 사전 점검에서 PowerShell 시작·읽기와 Skill 발견이 통과했고, 쓰기 거절과 네트워크 차단을 확인했다. Runtime app-server의 인증 상태 조회 경로에서 할당량 정보를 얻지 못했다. `account/rateLimits/read`가 RPC 오류 `-32600`을 반환했다. 직전 Runtime 할당량 실패와 Judge의 확정 429 이후 복구를 입증할 자료는 현재 대기 중이다. [현재 슬롯][recheck-slots] · [MXC 사전 점검][recheck-mxc] · [Runtime 할당량 조회][recheck-quota]

[pipeline]: ../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/pipeline.json
[resume]: ../artifacts/metadata/step9-6/resume-map.json
[resume-time]: ../artifacts/metadata/step9-6/pipeline-resume-timing.json
[suite]: ../artifacts/metadata/step9-6/unittest-final.log
[first-suite]: ../artifacts/metadata/step9-6/unittest.log
[frozen]: ../artifacts/metadata/step9-4/project/frozen-plan.json
[base-plan]: ../artifacts/metadata/regression-fa16d09b76734b089fb52a199e020b70/baseline-execution-plan.json
[new-plan]: ../artifacts/metadata/regression-fa16d09b76734b089fb52a199e020b70/candidate-execution-plan.json
[runtime-trace]: ../artifacts/metadata/step9-5-implementation/artifacts/traces/3200a043ef324c538c4d7b198c9ae2d5/trace.jsonl
[managed]: ../artifacts/metadata/step9-6/preflight-20561eb7d03541c4b133ada256ef1251/result.json
[mxc]: ../artifacts/metadata/step9-6/preflight-7ce67f43e6a14970bbfea17e35210959/result.json
[judge-access]: ../artifacts/metadata/step9-6/judge-access-abf9afe9da494c8faf8c05b26a663429/result.json
[judge-replay]: ../artifacts/metadata/step9-6/judge-replay-fa7a1c342bae49e3b5f5bd7e5b963b3d/result.json
[judge-receipt]: ../artifacts/metadata/step9-6/judge-recovery/calibration-pc92-format/judge-82dc4806d452cf96f131f3bc448118074a9d23a312407d1224516b3d18e07555-receipt.json
[candidate]: ../artifacts/metadata/step9-5-implementation/candidate.json
[diff]: ../artifacts/metadata/step9-5-implementation/candidate.diff
[historical-comparison]: step9-4-prompt-coach-e2e.md
[audit]: ../artifacts/metadata/step9-6/slot-audit.json
[before]: ../artifacts/metadata/step9-6/integrity-before.json
[after]: ../artifacts/metadata/step9-6/integrity-after.json
[codex-key-resume]: ../artifacts/metadata/step9-6/pipeline-resume-codex-key.log
[codex-key-live-repair]: ../artifacts/metadata/step9-6/live-repair-codex-key.log
[codex-key-first]: ../artifacts/metadata/step9-6/unittest-codex-key.log
[codex-key-targeted]: ../artifacts/metadata/step9-6/unittest-codex-key-targeted.log
[codex-key-suite]: ../artifacts/metadata/step9-6/unittest-codex-key-final.log
[recheck-slots]: ../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/slot-checkpoint-d8e25fbc99e54d8f9cf80440880e19db.json
[recheck-mxc]: ../artifacts/metadata/step9-6/preflight-519be58bfb3e4f83a14ffffe5bbda20a/result.json
[recheck-quota]: ../artifacts/metadata/step9-6/runtime-quota-dd5f51fd77364abba26a350a4cabf479.json
[post-billing]: ../artifacts/metadata/step9-6/post-billing-resume.json
[post-billing-judge]: ../artifacts/metadata/step9-6/judge-recovery-e4794416b6874062ae41a55df4e815f5/result.json
[live-conflict]: ../artifacts/responses/6ab11f7275304705ae8f01ed719aa30d/response.md
[live-exception]: ../artifacts/responses/13bb1590762e43b48420e4e00f8ecd4f/response.md
[live-powershell-response]: ../artifacts/responses/88c2e81235c244bb92d443d9e6a37da1/response.md
[live-powershell-trace]: ../artifacts/traces/88c2e81235c244bb92d443d9e6a37da1/trace.jsonl
[live-vote-one]: ../artifacts/metadata/evaluation-cc8f0d3476454293a2b5532397761714/evaluation.json
[live-vote-two]: ../artifacts/metadata/evaluation-85d22a00c01f4b1fa9be26fcdb278a21/evaluation.json
