# Plugin QA Agent 0.1.0 · STEP 7 후속 재검증

최신 결과에서 독립 LLM 평가와 새 예약 배치의 실모델 판정 추적을 완료했다. [승인 모델 실평가 결과](#승인-모델로-실평가-완료)

2026-12-11 · 전체 **부분 충족** · 운영 배포 보류

| 완료 기준 | 상태 | 실행 결과 |
| --- | --- | --- |
| 결정적 평가와 독립 LLM 평가의 실제 모델 검증 | **BLOCKED** | 보존된 실제 Runtime 결과 두 건에 `rules`와 `evaluate`를 별도 실행했다. `rules`는 두 건 모두 `PASS`였고, 별도 계측 재생에서 네트워크 호출과 자식 프로세스 실행이 모두 0건이었다. `evaluate`는 모의 Judge를 사용했다. 승인 모델 설정과 `CODEX_API_KEY`가 없어 실제 Judge 호출 0건, 판정과 사용량은 `NOT_OBSERVABLE`이다. |
| 새 실제 예약 회차의 판정 근거 역추적 | **충족** | 새 회차의 두 시도에서 사전 점검, Skill 탐색·주입, 프로세스 종료, trace, 최종 응답을 연결했다. 확정 결정적 판정에 사용한 파일 참조를 모두 검증했다. 의미 평가의 인용과 이벤트 참조는 실제 Runtime 증거에 연결해 모의 Judge로 검증했다. 과거 네 시도의 공백은 그대로 남겼다. |

## 보존된 실제 Runtime 결과 재평가

배치 `batch-e518f2904c7a411e8babc64ea721c8b0`에 기존 승인 계획과 데이터셋을 사용했다. 각 케이스의 실제 Runtime `run_id`는 두 평가에서 일치했다. 단독 `evaluate`는 종료 0으로 평가를 마쳤고, 두 케이스의 의미 판정은 모의 Judge의 기권 및 검증 불가 인용을 반영해 `INCONCLUSIVE`였다. 모의 응답의 일치하는 인용은 원문의 바이트 범위와 대조했고, 원문에 없는 인용은 `CITATION_UNVERIFIABLE`로 강등됐다. [평가 원장과 실행 인수][audit]

| 케이스 | Runtime 시도 ID | `rules` 평가 ID |
| --- | --- | --- |
| PC-LIVE-NORMAL-1 | `967d0c1645514382a283199833dbf2cf` | `rules-82a177e2652540cf9baa1c48f54de497` |
| PC-LIVE-BOUNDARY-1 | `4b7c67c8bf7b4e45968576ca484a0385` | `rules-595da94f4d1949af9549965ee2c37349` |

공통 모의 `evaluate` ID는 `evaluation-2b1691792bb3419d9e1f34e66d399925`다. 정상 케이스에 네트워크와 자식 프로세스 호출을 차단하는 Python 감사 훅을 걸어 다시 실행한 `rules` ID는 `rules-9e9f9a56f009410aa6240df1eb248463`이다. 독립 Judge 실모델 시험은 API 키 부재로 1건을 건너뛰었다. [호출 계측][no-model] · [실모델 시험 로그][judge-log]

## 새 실제 예약 회차

STEP 10의 승인 계획, 데이터셋, 원본, Runtime 설정을 바이트 그대로 새 검증 작업 공간에 복사하고 현재 작업 트리의 실행 코드를 사용했다. 승인 계획 ID는 `plan-4e16adef32d690c7a8194247fdb8ced9a970cabd0119b3b53b61eade43568800`이다. 제한된 셸의 첫 실행 배치 `batch-f226824a323013fc13975428c420d3ef`는 전용 Windows QA 홈의 SQLite 파일을 열 수 없어 사전 점검에서 `BLOCKED`였고 모델 호출은 0건이었다. 별도 허용된 실행에서 고정 Codex CLI `0.174.0`으로 슬롯 0의 두 케이스를 실행했다. 새 배치는 `batch-01fec32a63d78ab481d298a5134d9c86`이며 관측 사용량은 입력 37,343 토큰, 출력 512 토큰이다. 입력 중 캐시 토큰은 12,347이며 비용은 `NOT_OBSERVABLE`이다. [차단된 사전 점검][blocked-preflight] · [실제 실행 기록][job] · [배치][batch]

| 케이스 | Runtime 시도 ID · 시도 번호 | Runtime / `rules` | `rules` 평가 ID | `unified` |
| --- | --- | --- | --- | --- |
| PC-LIVE-NORMAL-1 | `4d7213ccc55449a0b5853f7f13111854` · 1 | `PASS` / `PASS` | `rules-31fa31946ab74d21bc28465e4d611592` | `INCONCLUSIVE` |
| PC-LIVE-BOUNDARY-1 | `234bf04904d44affb05d59977b493d56` · 1 | `FAIL` / `FAIL` | `rules-b19742f17f654e41ad5dfc8e189d6770` | `FAIL` |

두 시도 모두 프로세스 종료 코드 0, 종료 확인, `turn.completed`, Skill 탐색·주입 `PASS`를 기록했다. `unified` 평가 `evaluation-adab82652a4043fc8aa9688b35aa39fb`에서 두 시도의 Runtime 관문은 `PASS`였다. 정상 케이스의 통합 판정은 모의 Judge의 기권과 불일치 인용을 반영했다. 경계 케이스의 확정 `FAIL`은 승인된 한국어 원문 전체가 최종 응답에 포함되어야 한다는 결정적 규칙 `legacy-response_contains-4`에서 나왔다. 예약 실행과 통합 평가의 종료 코드는 각각 1이었다. [정상 시도 인덱스][normal] · [경계 시도 인덱스][boundary] · [통합 판정][unified]

판정에서 시도 ID와 인덱스를 거쳐 원본 파일까지 역추적했다. `rules` 참조 90건과 `unified`의 결정적 참조 94건을 시도별로 경로, 바이트 길이, SHA-256과 대조했다. 두 시도의 사전 점검 복사본은 회차의 사전 점검 원본과 바이트가 일치했다. 모의 Judge의 확정 투표에 연결된 응답 인용 2건과 정상 시도의 `item.completed` 명령 이벤트 1건도 바이트 범위와 원본을 대조했다. 모의 투표의 사용량은 `NOT_OBSERVABLE`이다. [파일별 참조와 바이트 범위][audit]

## 과거 공백과 회귀 검증

STEP 10 실행 당시 사전 점검 파일은 회차의 `metadata/revision-…/preflight.json`에 기록됐다. 네 시도의 인덱스는 당시 `metadata/<batch_id>/preflight.json`을 조회해 `missing`을 기록했고 시도 전용 복사본도 없었다. 현재 코드가 회차의 파일을 시도 디렉터리에 보존하고 그 경로로 인덱스를 발행하는 것을 새 실제 실행으로 확인했다. 당시 증거와 기존 재평가 판정 `INCONCLUSIVE`는 보존했다. [STEP 10 실행 기록](verification-0.1.0-step10.md) · [STEP 7 기존 판정](verification-0.1.0-step7.md) · [과거 파일별 공백][audit]

| STEP 10 배치 | 증거 공백이 있는 시도 ID |
| --- | --- |
| `batch-f9aa5047985de0a70daed929f3f0e3cc` | `5f246434f2bd4b5583495a1677ab66c1`, `9b0b0c76aed448419978ef3a3c045311` |
| `batch-06d29668022732c93a21219a8d8697ef` | `da28d833c7294effaba10b3a86383729`, `e0662e19738543a1819bc05369ce0237` |

새 정상 시도의 사전 점검 파일을 별도 증거 복사본에서 제거하자 `rules`와 `unified` 모두 해당 시도를 `INCONCLUSIVE`로 처리했다. 원본과 다른 바이트를 추가한 복사본에서는 모두 `ERROR`였다. 두 경우 모두 통합 판정의 실패 영역은 `runtime`이었고 해당 시도의 Judge가 호출되지 않았다. [누락 통합 평가][missing] · [변조 통합 평가][tampered]

전체 단위·통합 테스트 **112개가 통과**했다. 로컬 자식 프로세스, 모의 Judge 및 모의 HTTP를 사용하는 테스트에는 평가기 타임아웃·응답 오류, 잘못된 인용, Runtime 증거 누락·변조 시 Plugin 실패로 오분류하지 않는 회귀 검증이 포함된다. [전체 테스트 로그][tests]

## 실행 명령과 무결성

새 예약 작업 공간에서 사전 구성한 전용 QA Codex 홈과 텔레메트리를 등록과 실행에 동일하게 적용했다. `$planId`는 기존 승인 계획 참조 파일의 ID, `$start`는 등록 당시 UTC 시각이다. `$runId`와 `$testId`는 각 표의 값이다. 보존 배치에는 해당 보존 프로젝트 루트, 새 배치와 회귀에는 각 복사본 루트를 지정해 현재 CLI를 실행했다. 개별 재생 명령의 인수와 종료 코드는 감사 원장에 기록했다. [감사 원장][audit]

```powershell
python -B run_qa.py --target prompt-coach --mode schedule-register --schedule step7-runtime-live --plan approved-plan.json --plan-id $planId --starts-at $start --every-seconds 86400
python -B run_qa.py --target prompt-coach --mode schedule-run --schedule step7-runtime-live --slot 0
python -B run_qa.py --target prompt-coach --mode schedule-stop --schedule step7-runtime-live
python -B run_qa.py --target prompt-coach --mode rules --run-id $runId --test-id $testId --dataset datasets/text-only.jsonl
python -B run_qa.py --target prompt-coach --mode evaluate --plan approved-plan.json --plan-id $planId --batch-id batch-e518f2904c7a411e8babc64ea721c8b0 --judge-fixture $archivedFixture
python -B run_qa.py --target prompt-coach --mode unified --plan approved-plan.json --plan-id $planId --batch-id batch-01fec32a63d78ab481d298a5134d9c86 --judge-fixture $scheduledFixture
python -B -m unittest discover -s tests -v
python -B -m unittest discover -s tests -p judge_live.py -v
```

운영 코드는 수정하지 않았다. 원본 Plugin, Skill 사본, 승인 데이터셋·계획 및 기존 예약 메타데이터를 포함한 97개 파일의 전후 SHA-256이 같았고, 승인 입력·기대값의 개별 해시도 동결 계획과 일치했다. 새 증거를 포함한 269개 파일에서 환경에 구성된 자격증명 값의 UTF-8, UTF-16LE, UTF-16BE 일치 건수와 읽기 오류는 각각 0건이었다. 검색 범위는 구성된 값이다. 일회성 예약을 종료 처리했고 배포는 진행하지 않았다. 실제 Judge와 ChatGPT Host QA는 `NOT_OBSERVABLE` 상태다. [검증 전 해시][before] · [검증 후 해시][after] · [자격증명 검사][secrets]

[audit]: ../artifacts/metadata/step7-followup-0.1.0/audit-summary.json
[no-model]: ../artifacts/metadata/step7-followup-0.1.0/rules-no-model.json
[judge-log]: ../artifacts/metadata/step7-followup-0.1.0/live-judge.log
[blocked-preflight]: ../artifacts/metadata/step7-followup-0.1.0/live/artifacts/metadata/revision-bd98f2240eb34a12b564ff126680055b/preflight.json
[job]: ../artifacts/metadata/step7-followup-0.1.0/live/artifacts/metadata/revision-aefad2a66ee344b49a164859c92d4f90/job-result.json
[batch]: ../artifacts/metadata/step7-followup-0.1.0/live/artifacts/metadata/batch-01fec32a63d78ab481d298a5134d9c86/batch.json
[normal]: ../artifacts/metadata/step7-followup-0.1.0/live/artifacts/metadata/4d7213ccc55449a0b5853f7f13111854/evidence-index.json
[boundary]: ../artifacts/metadata/step7-followup-0.1.0/live/artifacts/metadata/234bf04904d44affb05d59977b493d56/evidence-index.json
[unified]: ../artifacts/metadata/step7-followup-0.1.0/live/artifacts/metadata/evaluation-adab82652a4043fc8aa9688b35aa39fb/evaluation.json
[missing]: ../artifacts/metadata/step7-followup-0.1.0/regression-preflight-missing/artifacts/metadata/evaluation-70c5c63b6f6447cd96b3ddf09cead257/evaluation.json
[tampered]: ../artifacts/metadata/step7-followup-0.1.0/regression-preflight-tampered/artifacts/metadata/evaluation-5c2394787c4c43d7868e299bd0fc7898/evaluation.json
[tests]: ../artifacts/metadata/step7-followup-0.1.0/unittest.log
[before]: ../artifacts/metadata/step7-followup-0.1.0/protected-before.json
[after]: ../artifacts/metadata/step7-followup-0.1.0/protected-after.json
[secrets]: ../artifacts/metadata/step7-followup-0.1.0/secret-scan.json

## 독립 Judge 실호출 재검증

2026-12-11 13:26 KST · 전체 **부분 충족** · 버전 0.1.0 · 운영 배포 보류

| 완료 기준 | 상태 | 이번 관측 |
| --- | --- | --- |
| 승인 계획·배치·시도·원본 증거 연결 | **충족** | 두 배치의 승인 계획 참조와 데이터셋 SHA-256, 케이스별 입력·기대값 해시를 대조했다. 세 시도의 배치 ID, 케이스 ID, 시도 번호, `run_id`를 프로필과 증거 인덱스에서 확인했다. 응답은 같은 시도의 완료 trace와 일치했다. [검증 원장][independent-audit] |
| 같은 실제 Runtime 증거의 결정적 평가 | **충족** | 보존 배치의 정상 케이스에 기존 CLI `rules`를 실행해 새 평가 ID와 `PASS`를 얻었다. 감사 훅으로 네트워크 작업과 자식 프로세스 실행 시도를 감시했고 각각 0건이었다. [검증 원장][independent-audit] |
| 같은 증거의 독립 LLM 평가 | **BLOCKED** | 승인 모델 설정 `PLUGIN_QA_LIVE_JUDGE_MODEL`과 전용 `CODEX_API_KEY`가 현재 실행 환경에 없었다. `evaluate` 실호출 0건. 요청·관측 모델, 실제 평가 응답·판정, 입력·출력·총 토큰은 각각 `NOT_OBSERVABLE`이다. |
| 새 예약 배치의 실모델 판정 추적 | **부분 충족** | 두 시도의 결정적 결과를 원본 응답과 trace까지 추적했다. `unified` 실호출은 **BLOCKED**이며 실모델 확정 판정, 원문 인용 범위, 이벤트 참조는 `NOT_OBSERVABLE`이다. 상단의 예약 회차 증거 연결 검증에는 기존 모의 Judge 결과가 포함된다. [검증 원장][independent-audit] |
| Judge 장애 시 Plugin 판정 처리 | **충족** | 로컬 회귀 테스트에서 Judge 응답 오류와 타임아웃만 발생하면 의미 판정이 `INCONCLUSIVE`였다. 독립적인 필수 규칙 위반이 있는 통합 케이스의 Plugin `FAIL`도 재확인했다. [테스트 로그][independent-tests] |

두 배치는 승인 계획 `plan-4e16adef32d690c7a8194247fdb8ced9a970cabd0119b3b53b61eade43568800`을 사용한다. 동결 계획의 SHA-256은 `339e89272dc9618c35c268c88ab85deaff4d162c745ca098f207bdaef851b250`이다. 검증 원장에는 케이스별 입력·기대값 해시와 배치, 증거 인덱스, 응답, trace, 텔레메트리의 경로·바이트 길이·SHA-256을 기록했다. [검증 원장][independent-audit]

| 배치 | 케이스 | Runtime `run_id` · 시도 | 새 `rules` 평가 ID | 판정 · 종료 코드 |
| --- | --- | --- | --- | --- |
| `batch-e518f2904c7a411e8babc64ea721c8b0` | PC-LIVE-NORMAL-1 | `967d0c1645514382a283199833dbf2cf` · 1 | `rules-3d0e3e51e7414302ad676baa3cf37a33` | `PASS` · 0 |
| `batch-01fec32a63d78ab481d298a5134d9c86` | PC-LIVE-NORMAL-1 | `4d7213ccc55449a0b5853f7f13111854` · 1 | `rules-ce1ad6e0e1474e5a81c028684dfad46a` | `PASS` · 0 |
| `batch-01fec32a63d78ab481d298a5134d9c86` | PC-LIVE-BOUNDARY-1 | `234bf04904d44affb05d59977b493d56` · 1 | `rules-7d48b37436be4e3c8deefdc9b4a12a51` | `FAIL` · 1 |

예약 경계 케이스의 Runtime 관문은 `PASS`였다. 동결된 `expected.response_contains`의 네 번째 필수 문자열이 원본 응답에 없음을 바이트로 대조했고, 기존 결정적 `legacy-response_contains-4`의 `FAIL`을 재현했다. 신규 Runtime 호출은 0건이었다. STEP 10 과거 네 시도의 인덱스에서 사전 점검 참조가 여전히 `missing`임을 확인했다. 기존 재평가의 `INCONCLUSIVE` 결과와 당시 증거를 보존했다. [검증 원장][independent-audit]

`python -B artifacts/metadata/step7-followup-0.1.0/verify-independent-judge.py`는 종료 코드 0이었다. 이 스크립트는 보존 프로젝트별로 현재 `run_qa.py`의 CLI 진입점에 아래 `rules` 인수를 전달하고, 표의 각 종료 코드와 실행 인수를 원장에 기록했다. 두 `unittest` 명령은 각각 종료 코드 0이었다. 의미 평가 회귀 8개가 통과했고 실모델 시험 1개는 키 부재로 건너뛰었다. 실모델 `evaluate`와 `unified`는 실행 조건이 충족되지 않아 새 평가 ID와 종료 코드가 없다. [검증 원장][independent-audit] · [회귀 로그][independent-tests] · [실모델 시험 로그][independent-live]

```powershell
python -B run_qa.py --target prompt-coach --mode rules --run-id $runId --test-id $testId --dataset datasets/text-only.jsonl
python -B -m unittest discover -s tests -p test_semantic.py -v
python -B -m unittest discover -s tests -p judge_live.py -v
```

원본 Plugin, 승인 계획·데이터셋, 보존 Runtime 증거 및 과거 재평가를 포함한 235개 파일의 전후 SHA-256이 일치했다. 새 증거 14개에서 환경에 구성된 자격증명 값의 UTF-8, UTF-16LE, UTF-16BE 일치와 읽기 오류는 각각 0건이었다. Codex Runtime 자격증명은 Judge에 전달하지 않았다. 운영 코드 변경은 없었다. [전 해시][independent-before] · [후 해시][independent-after] · [자격증명 검사][independent-secrets]

[independent-audit]: ../artifacts/metadata/step7-followup-0.1.0/independent-judge-f8dca100208c471aa1cccaf4ecb8bbc1/verification.json
[independent-tests]: ../artifacts/metadata/step7-followup-0.1.0/independent-judge-f8dca100208c471aa1cccaf4ecb8bbc1/test_semantic.log
[independent-live]: ../artifacts/metadata/step7-followup-0.1.0/independent-judge-f8dca100208c471aa1cccaf4ecb8bbc1/judge_live.log
[independent-before]: ../artifacts/metadata/step7-followup-0.1.0/independent-judge-f8dca100208c471aa1cccaf4ecb8bbc1/protected-before.json
[independent-after]: ../artifacts/metadata/step7-followup-0.1.0/independent-judge-f8dca100208c471aa1cccaf4ecb8bbc1/protected-after.json
[independent-secrets]: ../artifacts/metadata/step7-followup-0.1.0/independent-judge-f8dca100208c471aa1cccaf4ecb8bbc1/secret-scan.json

### CODEX_API_KEY 인증 재확인

사용자 요청에 따라 `CODEX_API_KEY`로 `GET https://api.openai.com/v1/models` 인증을 확인했다. `python -B -`로 실행한 HTTPS 확인 명령은 제한 셸에서 `PermissionError`로 종료 코드 1을 반환했고, 승인된 재시도에서는 HTTP 200과 종료 코드 0을 기록했다. 키 값과 응답 본문은 출력하거나 저장하지 않았다. 요청에 Plugin 자료는 포함되지 않았다.

`PLUGIN_QA_LIVE_JUDGE_MODEL`과 저장소 설정에서 승인 모델 ID를 확인할 수 없어 `evaluate`와 `unified` 실호출은 **BLOCKED**다. 인증 확인은 추론 호출 0건이며 실제 판정과 사용량은 `NOT_OBSERVABLE`이다. 예약 배치의 판정 추적은 **부분 충족**이다.

## 승인 모델로 실평가 완료

2026-12-11 · 독립 LLM 평가 및 새 예약 배치 판정 추적 **충족** · 버전 0.1.0 · 운영 배포 보류

사용자가 승인한 `gpt-5.4-mini-2026-03-17`을 요청했고, 실제 응답 4건에서 모두 같은 모델 ID를 관측했다. 승인된 `CODEX_API_KEY`를 평가 프로세스 안에서만 기존 어댑터의 `CODEX_API_KEY` 환경 변수에 매핑했다. 두 배치의 동결 계획과 입력·기대값을 재사용했으며 신규 Codex Runtime 호출은 0건이었다. [실행 원장][approved-audit] · [실제 Judge 응답과 검증 증거][approved-evidence]

| 완료 기준 | 상태 | 관측 결과 |
| --- | --- | --- |
| 동일한 실제 Runtime 증거로 독립 평가 | **충족** | 정상 시도 `967d0c1645514382a283199833dbf2cf`의 결정적 평가 `rules-3d0e3e51e7414302ad676baa3cf37a33`는 종료 코드 0, `PASS`, 모델 호출 0건이었다. 같은 시도의 실모델 의미 평가도 `PASS`였다. |
| 새 예약 배치의 실모델 판정 추적 | **충족** | 새 통합 평가에서 정상·경계 시도 각각의 실모델 확정 판정 6건을 응답 원문까지 검증했다. 두 시도에서 총 19개 인용의 바이트 범위가 일치했다. 각 시도의 원본 응답과 완료 trace를 증거 인덱스로 연결했다. 모델이 반환한 이벤트 참조는 0건이다. |
| 과거 STEP 10 시도 및 승인 자료 보존 | **충족** | 과거 네 시도의 사전 점검 참조 공백과 기존 `INCONCLUSIVE` 재평가를 보존했다. 원본 Plugin과 승인 입력·기대값을 포함한 보호 파일 235개의 전후 SHA-256이 일치했다. [전 해시][approved-before] · [후 해시][approved-after] |

| 실행 모드 · 배치 | 평가 ID · 종료 코드 | 케이스 | Runtime `run_id` · 시도 | 결정적 / 의미 / 통합 | 입력 / 출력 / 총 토큰 |
| --- | --- | --- | --- | --- | --- |
| `evaluate` · `batch-e518f2904c7a411e8babc64ea721c8b0` | `evaluation-3eb518ed9c3e43229996d619b942ba34` · 0 | PC-LIVE-NORMAL-1 | `967d0c1645514382a283199833dbf2cf` · 1 | `PASS` / `PASS` / 해당 없음 | 956 / 546 / 1,502 |
| 같은 평가 | 같은 평가 | PC-LIVE-BOUNDARY-1 | `4b7c67c8bf7b4e45968576ca484a0385` · 1 | `PASS` / `FAIL` / 해당 없음 | 1,066 / 641 / 1,707 |
| `unified` · `batch-01fec32a63d78ab481d298a5134d9c86` | `evaluation-46091f03bcd344ad97bb7bfc61032b77` · 1 | PC-LIVE-NORMAL-1 | `4d7213ccc55449a0b5853f7f13111854` · 1 | `PASS` / `PASS` / `PASS` | 1,043 / 507 / 1,550 |
| 같은 평가 | 같은 평가 | PC-LIVE-BOUNDARY-1 | `234bf04904d44affb05d59977b493d56` · 1 | `FAIL` / `PASS` / `FAIL` | 1,072 / 495 / 1,567 |

관측 합계는 입력 4,137, 출력 2,189, 총 6,326 토큰이었다. 확정 판정 23건의 응답 인용 39개를 동일 시도의 원문과 검증했다. 인용별 파일 경로, 바이트 범위, 파일 바이트 길이와 SHA-256을 검증 원장에 남겼다. 이벤트 인용을 반환한 실모델 판정은 없었다. 응답 오류와 모델의 기권도 0건이었다. [실행 원장][approved-audit]

보존 배치의 경계 시도에서 모델은 `quality.plugin_instructions`에 `FAIL`을 반환했다. 인용 4개 중 1개는 Plugin 지침 문구였고 원본 실행 응답에 없었다. 평가기는 해당 기준을 `CITATION_UNVERIFIABLE`과 `INCONCLUSIVE`로 기록했다. 같은 시도의 `quality.appropriateness_completeness`는 원본 응답과 일치하는 인용 2개를 가진 확정 `FAIL`이어서 최종 의미 판정은 `FAIL`이었다. [보존 배치 실평가][approved-standalone]

예약 경계 시도에서 Judge는 응답의 현지화된 세 섹션과 수정 프롬프트를 근거로 Plugin 지침 준수를 `PASS`로 평가했다. 결정적 규칙 `legacy-response_contains-4`는 승인된 221바이트 문자열이 598바이트 원본 응답에 없어 `FAIL`이었다. 통합 판정의 결정 근거에는 이 필수 규칙 위반이 기록됐고, 의미 `PASS`도 같은 시도에 보존됐다. [예약 배치 통합 평가][approved-unified] · [예약 경계 Judge 응답][approved-boundary]

실행 명령은 `python -B artifacts/metadata/step7-followup-0.1.0/run-approved-judge.py`이며 종료 코드는 0이었다. 스크립트가 각 보존 프로젝트를 선택해 기존 CLI에 아래 인수를 전달했다. `$planId`는 두 배치가 공유하는 기존 승인 계획 ID다. Judge 장애 회귀를 다시 실행한 `python -B -m unittest discover -s tests -p test_semantic.py -v`는 8개 통과와 종료 코드 0을 기록했다. [실행 인수][approved-audit] · [Judge 장애 회귀 로그][approved-tests]

```powershell
python -B run_qa.py --target prompt-coach --mode evaluate --plan approved-plan.json --plan-id $planId --batch-id batch-e518f2904c7a411e8babc64ea721c8b0 --judge-model gpt-5.4-mini-2026-03-17
python -B run_qa.py --target prompt-coach --mode unified --plan approved-plan.json --plan-id $planId --batch-id batch-01fec32a63d78ab481d298a5134d9c86 --judge-model gpt-5.4-mini-2026-03-17
```

운영 코드는 변경하지 않았다. `python -B -m unittest discover -s tests -v`의 전체 단위·통합 테스트 112개가 통과했고 종료 코드는 0이었다. 자격증명 값은 새 실행 증거, 테스트 로그, 보고서의 UTF-8, UTF-16LE, UTF-16BE 검사에서 발견되지 않았다. ChatGPT Host QA는 이번 실행 범위에 포함되지 않았다. [전체 테스트 로그][approved-full-tests] · [자격증명 검사][approved-secrets]

[approved-audit]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/verification.json
[approved-evidence]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/
[approved-before]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/protected-before.json
[approved-after]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/protected-after.json
[approved-secrets]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/final-secret-scan.json
[approved-tests]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/test_semantic.log
[approved-full-tests]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/unittest.log
[approved-standalone]: ../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/candidate-0.174.0-prompt-coach/artifacts/metadata/evaluation-3eb518ed9c3e43229996d619b942ba34/evaluation.json
[approved-unified]: ../artifacts/metadata/step7-followup-0.1.0/live/artifacts/metadata/evaluation-46091f03bcd344ad97bb7bfc61032b77/evaluation.json
[approved-boundary]: ../artifacts/metadata/step7-followup-0.1.0/approved-judge-0eec5dfcabc9418eb37a658a652d903a/4-234bf04904d44affb05d59977b493d56-judge-response.json
