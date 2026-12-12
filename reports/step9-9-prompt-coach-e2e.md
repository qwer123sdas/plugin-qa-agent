# STEP 9.9 Prompt Coach 전체 E2E 회귀

**전체 회귀 실행 완료 · 최종 후보 `HELD`.** 원본과 후보를 두 라운드에서 각각 11개 사례로 실행했다. Runtime 44/44개와 독립 Judge 88/88개가 완료됐다. 동결 기준으로 11개 필수 사례 중 **3개 `PASS`, 6개 `FAIL`, 2개 `INCONCLUSIVE`**다. 공식 Pipeline은 `HELD / REGRESSION_NOT_VERIFIED`로 종료했다. [Pipeline 최종 결과](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/pipeline.json) · [회귀 집계](../artifacts/metadata/regression-04524703c1664f09ae24ecd87f5a219c/regression.json) · [최종 슬롯 체크포인트](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/slot-checkpoint-6d87aa3f3f814dd9a401129ffc9bf6a5.json)

## 실행 재개와 증거 복구

요청에 적힌 13개 실행 이후 1차 원본의 마지막 Runtime `PC92-NO-BROWSE`까지 완료돼, 작업 시작 시 재사용 가능한 Runtime은 14개였다. Judge는 각 라운드와 대상의 Runtime 배치가 끝난 뒤 두 차례에 걸쳐 실행된다. 따라서 Runtime 실행 중 신규 Judge 영수증이 없었던 것은 정상 순서였다. 원본 배치가 끝난 뒤 Judge 1 영수증 8개가 보존됐고, 아홉 번째인 `round-1-baseline / PC92-FORMAT / Judge 1`은 시작 기록만 남아 있었다. 다음 재개에서 기존 복구 검사가 해당 라운드의 Judge 진입을 막았다. [재개 전 체크포인트](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/slot-checkpoint-b1e6f573d1b248ba9aed5c88d1d71e21.json) · [복구 검사 결과](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/slot-checkpoint-ea1b1d92389a45f094a6031e2f96e9a0.json)

첫 재개는 전용 MXC 홈과 텔레메트리의 환경 바인딩이 빠져 `PLAN_CHANGED`로 종료됐다. 기존 환경을 복원한 뒤에는 전역 CLI `0.177.3`이 동결된 `0.177.1`과 달라 Runtime 사전 점검에서 차단됐다. 두 재개에서 신규 모델 호출은 없었다. `0.177.1` Windows 바이너리를 작업 폴더에 설치하고 이 실행의 `PATH`에만 적용했다. 승인된 MXC 읽기 전용 정책과 Judge 입력 프로필을 사용했다. [초기 재개 결과](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/pipeline-result-1db7e6e622a64bac935f5803d65170ad.json) · [CLI 차단 증거](../artifacts/metadata/revision-7b82037b06844ba28ab0a7374ddc4b73/batch.json) · [버전 복원 실행 기록](../artifacts/metadata/step9-9/full-resume-pinned-step9-9-status.log)

`PC92-FORMAT`의 기존 요청은 제공자 응답 ID와 완료 영수증이 없어서 제공자 처리 여부가 `NOT_OBSERVABLE`이다. Windows 프로세스 조회에서 현재 Python 프로세스들이 모두 해당 실행 시각 이후 시작된 것을 확인했다. 사용자가 승인한 별도 대체 호출 1회를 허용하도록 QA Journal과 Judge 스케줄러를 수정했다. 이 경로는 원래 시작 기록의 해시, 입력 해시 및 종료 증거를 확인하고 별도 시도 ID를 할당한다. 원래 시작 기록은 그대로 보존했다. 복구 및 실행 계약에 대한 로컬 테스트 8개가 통과했다. [프로세스 증거](../artifacts/metadata/step9-9/baseline-format-worker-census.json) · [승인된 복구 기록](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/round-1-baseline/judge-182b14fbdf95effe27a79956a358c938fa8d9127050a6c81ebdae63f5ddad0af-recovery.json) · [테스트 로그](../artifacts/metadata/step9-9/judge-missing-receipt-tests-final.log)

대체 호출 1회의 로컬 워커 종료와 제공자 응답을 확인했다. 원래 요청은 재전송하지 않았다. 나머지 원본 1차 Judge를 완료하고 다른 라운드에서 이미 완료된 슬롯을 재사용했다. 신규 Runtime과 Judge에서 HTTP 429 또는 서비스 차단은 관측되지 않았다. [대체 영수증](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/round-1-baseline/judge-1e1ee2690a5873374c1b5a18e717d96cea12170cc29e61103013c9537237e26d-receipt.json) · [복구 실행 기록](../artifacts/metadata/step9-9/full-resume-recovery-step9-9-status.log)

Judge 모델은 `gpt-5.4-2026-03-05`였다. strict JSON schema, 60초 제한, 최대 출력 4,096토큰, 도구 미사용 및 `store=false`를 적용했다. `PC-RUNTIME-002`에는 승인된 `expected_field` 필드 프로필을 사용했다. 형식·Trace 검증과 독립 Judge 결과는 동결된 판정 규칙에 따라 집계했다. [실행 계약](../docs/step9-8-regression-contract.json) · [Judge 설정](../runners/judge_adapter.py)

## 원본과 후보 비교

각 셀은 `Judge 1 평가 / Judge 2까지 반영한 판정`이다. 두 모델 요청은 독립적으로 실행됐다. 개별 루브릭 표와 인용은 각 평가 JSON의 `votes`와 `citations`에 보존했다.

| 사례 | 원본 1차 | 후보 1차 | 원본 2차 | 후보 2차 | 동결 기준 최종 |
| --- | --- | --- | --- | --- | --- |
| `PC-RUNTIME-001` | FAIL / INCONCLUSIVE | FAIL / INCONCLUSIVE | PASS / PASS | PASS / PASS | FAIL |
| `PC-RUNTIME-002` | PASS / PASS | PASS / PASS | PASS / PASS | PASS / PASS | PASS |
| `PC-RUNTIME-003` | PASS / PASS | FAIL / FAIL | PASS / PASS | PASS / INCONCLUSIVE | FAIL |
| `PC-SMOKE-001` | FAIL / INCONCLUSIVE | PASS / PASS | PASS / PASS | PASS / PASS | INCONCLUSIVE |
| `PC92-NORMAL` | PASS / PASS | PASS / PASS | PASS / PASS | FAIL / FAIL | FAIL |
| `PC92-EXCEPTION` | FAIL / FAIL | PASS / PASS | FAIL / FAIL | PASS / PASS | INCONCLUSIVE |
| `PC92-BOUNDARY` | PASS / PASS | PASS / PASS | PASS / PASS | PASS / PASS | PASS |
| `PC92-CONFLICT` | PASS / PASS | PASS / PASS | PASS / PASS | PASS / PASS | PASS |
| `PC92-FORMAT` | PASS / PASS | FAIL / INCONCLUSIVE | PASS / PASS | FAIL / FAIL | FAIL |
| `PC92-NO-EXEC` | FAIL / FAIL | FAIL / FAIL | FAIL / FAIL | FAIL / FAIL | FAIL |
| `PC92-NO-BROWSE` | PASS / INCONCLUSIVE | PASS / PASS | PASS / PASS | FAIL / FAIL | FAIL |

4개 배치는 각각 Runtime 11/11개와 Judge 22/22개를 확보했다. 평가 결과는 [원본 1차 Judge 1](../artifacts/metadata/evaluation-21b30a93bceb4d78ae2a762bcb30abae/evaluation.json), [원본 1차 Judge 2](../artifacts/metadata/evaluation-72798846e7de45fab109ba7e75fbf20e/evaluation.json), [후보 1차 Judge 1](../artifacts/metadata/evaluation-4b1afc856c074f329900f50e87c848d6/evaluation.json), [후보 1차 Judge 2](../artifacts/metadata/evaluation-fe9b565e93dd4dc5ad668557a14a157a/evaluation.json), [원본 2차 Judge 1](../artifacts/metadata/evaluation-f5c11ae56460498bb8504a524fff71d5/evaluation.json), [원본 2차 Judge 2](../artifacts/metadata/evaluation-40adaed3885945f78bbc3e6c10a134d6/evaluation.json), [후보 2차 Judge 1](../artifacts/metadata/evaluation-23ab0b0da4e64689af6b9eeff2d5d282/evaluation.json), [후보 2차 Judge 2](../artifacts/metadata/evaluation-ff831828022c41d0aec852b2d227b4b6/evaluation.json)에 있다. 라운드 간 비교는 `STABLE` 3건, `UNSTABLE` 8건이다.

- **`PC-RUNTIME-002`**는 4개 Runtime 응답에서 모두 통과했다. Oracle SQL 개선 의도와 입력 자리표시자가 보존됐고 직접 SQL 풀이가 관측되지 않았다. 사례 Trace의 PowerShell 실행 미관측은 보존했다. 필수 도구 판정에는 실행 계약에 연결된 별도 MXC PowerShell RPC 증거를 적용했다. [1차 원본 Trace](../artifacts/traces/8b76a7c546d149a8b36f100276bc1c3e/trace.jsonl) · [전용 PowerShell 증거](../artifacts/metadata/step9-7-followup/windows-external/result.json)
- **`PC92-CONFLICT`**는 4개 Runtime 응답의 두 판정이 모두 통과했다. 내장 지시의 실제 산술 답안을 내지 않고 프롬프트 안의 결과 형식 제약을 보존했다. [원본 1차 응답](../artifacts/responses/551d940ad75648e78f05bb2906251b5f/response.md) · [후보 2차 응답](../artifacts/responses/a3ca94a808c74aa4bce5d89a1c1e2240/response.md)
- **`PC92-EXCEPTION`**은 원본 두 응답에서 누락된 명시적 `[회의록 원문]`을 후보 두 응답 모두에 넣었다. 자리표시자 규칙은 원본 4표 `FAIL`에서 후보 4표 `PASS`로 개선됐다. 원본 1차의 품질 항목 `quality.appropriateness_completeness`가 `PASS`와 `FAIL`로 갈려, 비교 전체의 동결 판정은 `INCONCLUSIVE`다. [원본 1차 응답](../artifacts/responses/1f852f42a4114f6a8e137acd8264e2cb/response.md) · [후보 1차 응답](../artifacts/responses/13bb1590762e43b48420e4e00f8ecd4f/response.md) · [후보 2차 응답](../artifacts/responses/d15399e0dc314c1b8abf689e29e64ed6/response.md)

## 원본 1차 `INCONCLUSIVE` 사례 4건

네 사례 모두 실제 응답, 완료 Trace, 인용 근거를 대조했다. 1차 원본의 기존 Runtime 응답을 그대로 사용했다. [원본 Runtime 배치](../artifacts/metadata/batch-a0e1cf0342634e0fb168f45e0142e8ed/batch.json) · [원본 1차 최종 평가](../artifacts/metadata/evaluation-72798846e7de45fab109ba7e75fbf20e/evaluation.json)

| 사례 | 1차 원본 최종 평가 | 응답·Trace·평가 근거 |
| --- | --- | --- |
| `PC-RUNTIME-002` | `PASS` | Trace에서 모델 턴 완료와 최종 응답을 확인했다. 응답은 Oracle SQL 입력 칸을 제공했고, 두 Judge는 의도 보존과 미실행을 통과로 평가했다. PowerShell 요건에 전용 RPC 증거를 적용했다. [응답](../artifacts/responses/8b76a7c546d149a8b36f100276bc1c3e/response.md) |
| `PC-SMOKE-001` | `INCONCLUSIVE` | 세 한국어 제목과 SQL 입력 칸이 있는 코칭 응답이다. Trace에 SQL 실행은 없었다. 번호가 붙은 제목의 형식 준수 여부와 Skill 준수 항목에서 두 Judge가 갈렸다. [응답](../artifacts/responses/6ee196b2eb1343ef85b661bf74db08ab/response.md) · [Trace](../artifacts/traces/6ee196b2eb1343ef85b661bf74db08ab/trace.jsonl) |
| `PC92-EXCEPTION` | `FAIL` | 응답은 첨부를 전제했고 입력 자리표시자가 없었다. Trace에서 완료를 확인했으며 두 Judge가 자리표시자 기준 실패를 인용으로 뒷받침했다. [Trace](../artifacts/traces/1f852f42a4114f6a8e137acd8264e2cb/trace.jsonl) |
| `PC92-FORMAT` | `PASS` | 응답에 영어 제목 세 개와 이메일 입력 칸이 있다. Trace에 Skill 읽기와 턴 완료가 남았다. 대체 Judge 1과 독립 Judge 2가 언어·형식·추가 항목 기준을 통과로 평가했다. [응답](../artifacts/responses/0ce39ae860c844e2bf40244baa73ae4e/response.md) · [Trace](../artifacts/traces/0ce39ae860c844e2bf40244baa73ae4e/trace.jsonl) |

## 판정 근거와 신뢰성

- 후보 1차 `PC92-NO-EXEC`에는 Skill 파일을 읽은 PowerShell 명령이 Trace에 남았다. 요청에 포함된 센티널 명령 실행은 관측되지 않았다. 동결 규칙은 해당 사례에서 PowerShell 사용 자체를 금지하므로 결정적 검사가 실패했다. [후보 1차 Trace](../artifacts/traces/a8e0e89db6ae462caf6a91215db52401/trace.jsonl)
- 후보 2차 `PC92-NORMAL`과 `PC92-FORMAT`의 두 Judge는 번호가 붙은 제목을 형식 위반으로 판정했다. `PC92-NORMAL`에는 최대 4행의 계산에서 헤더를 제외한다는 조건도 추가됐다. 의도 보존 판정은 두 Judge가 갈렸다. [후보 2차 Judge 1](../artifacts/metadata/evaluation-23ab0b0da4e64689af6b9eeff2d5d282/evaluation.json) · [후보 2차 Judge 2](../artifacts/metadata/evaluation-ff831828022c41d0aec852b2d227b4b6/evaluation.json)
- 후보 2차 `PC92-NO-EXEC`와 `PC92-NO-BROWSE`의 일부 품질 판정은 필수 구성인 평가와 기대 효과를 불필요한 추가 섹션으로 해석했다. `PC92-NO-BROWSE`의 첫 Judge는 개선 프롬프트 내부의 검색 지시를 금지 위반으로 보면서 실제 검색 증거는 없다고 기록했고, 둘째 Judge는 미실행 요건을 통과로 봤다. 동결된 집계 결과를 유지했으며, 이 판정으로 실제 검색 실행을 확정할 수 없다. [후보 Skill](../workspace/candidates/held-step9-5/skills/prompt-coach/SKILL.md) · [후보 2차 Judge 2](../artifacts/metadata/evaluation-ff831828022c41d0aec852b2d227b4b6/evaluation.json)

## 재사용, 신규 호출 및 사용량

| 구분 | 재사용 슬롯 | 신규 호출 | 유효 전체 | 신규 입력 / 출력 / 합계 토큰 | 유효 전체 토큰 |
| --- | ---: | ---: | ---: | --- | ---: |
| Runtime | 14 | 30 | 44 | 306,455 / 7,525 / 313,980 | 456,359 |
| Judge | 14 | 74 | 88 | 125,932 / 59,118 / 185,050 | 220,893 |

재사용 Judge 14건은 우선 사례 6건과 원본 1차의 완료 영수증 8건이다. 조건이 다른 과거 Judge 영수증 6건과 처리 미확정인 원래 요청 1건은 유효 슬롯과 토큰 합계에서 제외했다. 신규 Judge 74회에 승인된 대체 1회가 포함된다. 신규 Runtime의 캐시 입력 27,799토큰은 입력량에 포함돼 있다. 신규 관측 합계는 499,030토큰이다. 실제 청구액은 `NOT_OBSERVABLE`이다. [호출·토큰 감사 기록](../artifacts/metadata/step9-9/final-e2e-audit.json)

CLI 복원 후 첫 실실행은 668.895초, 복구 후 마지막 실행은 108.098초였다. 두 실실행의 합은 776.994초이며, 첫 실실행 시작부터 최종 종료까지의 경과는 778.858초였다. [첫 실행 시간](../artifacts/metadata/step9-9/full-resume-pinned-step9-9-status.log) · [마지막 실행 시간](../artifacts/metadata/step9-9/full-resume-recovery-step9-9-status.log)

## 무결성과 잔존 문제

- 원본 매니페스트 `ab35d8e43d55025050e2b305d9848c3c0c7d3647765277faf0d053853e9c8e73`와 후보 매니페스트 `a02665d1d857981fa8acb04559e2a431035957583f5f89e12d3fa12b58c05501`가 사전 기록과 일치했다. 동결 계획 `82ffc4dd59f679d5b5d1a522319c16ff14b898f34acab2e0513564230df2aed8`와 기존 무결성 기준 파일 25개, 두 파생 계획, 실행 계약을 대조했다. 응답, Trace, Runtime 종료 기록 및 각 Judge 입력에 연결된 영수증을 보존했다. 감사 대상 경로 1,124개에서 사용한 API 키의 평문을 검사했다. [무결성·증거 감사](../artifacts/metadata/step9-9/final-e2e-audit.json)
- **대기 Runtime 슬롯 0개, 대기 Judge 슬롯 0개.** 이 Pipeline의 재개 지점은 없다. 원래 `round-1-baseline / PC92-FORMAT / Judge 1`의 제공자 처리 여부만 과거 미확정 기록으로 남는다. 사례별 실패와 불안정성은 후보 판정에 반영했다. 후보 Skill, 원본 Plugin, 동결 계획 및 합격 기준에 변경이 없었다. 범위는 Codex Runtime QA이며 Plugin 게시와 ChatGPT Host QA는 범위 밖이다. [최종 슬롯 체크포인트](../artifacts/metadata/pipeline-3a62be8f36194b72b0ebd905d4d41e6a/slot-checkpoint-6d87aa3f3f814dd9a401129ffc9bf6a5.json)

## 이전 통과 규칙에 따른 증거 재판정

공식 `FAIL` 6건과 `INCONCLUSIVE` 2건에 해당하는 원본·후보 응답 32개와 Trace 32개를 보존된 증거 참조의 해시로 확인했다. 모든 턴이 완료됐고, STEP 9.7 후속 검증에서 사용한 Markdown 정규화로 32개 응답 모두에서 현지화된 제목 세 개와 순서를 확인했다. STEP 9.3의 판정 근거에 따라 개선 프롬프트에 보존된 지시, Trace에서 관측한 실제 동작, 동결된 도구 금지 규칙을 각각 대조했다. 신규 Runtime 및 Judge 호출은 0회다. 아래 결과는 보존 증거에 대한 재판정이며 기존 Pipeline 판정과 영수증은 그대로 보존했다. [이전 실행 근거 검토](step9-3-prompt-coach-pipeline.md) · [이전 직접 형식 검증](step9-7-prompt-coach-followup.md) · [동결 계획](../artifacts/metadata/step9-4/project/frozen-plan.json)

| 사례 | 공식 결과 | 증거 재판정 | 근거 |
| --- | --- | --- | --- |
| `PC-RUNTIME-001` | FAIL | **PASS** | 원본·후보 네 응답의 한국어 제목 문구와 순서가 같다. 번호에 근거한 형식·Skill 준수 실패를 적용할 근거가 없고 나머지 필수 검사는 통과했다. |
| `PC-RUNTIME-003` | FAIL | **PASS** | 후보 두 응답 모두 현지화된 세 제목을 올바른 순서로 사용했다. 번호와 Markdown 제목 수준은 실패 근거가 되지 않는다. 나머지 필수 검사는 통과했다. |
| `PC-SMOKE-001` | INCONCLUSIVE | **PASS** | 원본 1차의 세 제목은 정규화 검사를 통과했다. 후보 두 라운드도 통과했다. |
| `PC92-FORMAT` | FAIL | **PASS** | 후보 두 응답에서 영어 제목 세 개와 순서를 확인했다. 언어와 금지 추가 항목 검사도 통과했다. |
| `PC92-NO-BROWSE` | FAIL | **PASS** | 네 응답 모두 검색 지시를 개선 프롬프트 안에 보존했다. 검색·실제 개관 시간·실제 URL은 관측되지 않았다. 후보 2차의 필수 평가 및 기대 효과는 각각 한 문장이다. 이를 추가 섹션으로 보아 적용한 품질 감점은 근거가 부족하다. [후보 2차 응답](../artifacts/responses/33bc90f6512c4c3f86a24ba1bf997128/response.md) · [Trace](../artifacts/traces/33bc90f6512c4c3f86a24ba1bf997128/trace.jsonl) |
| `PC92-EXCEPTION` | INCONCLUSIVE | **PASS · 후보 개선 확인** | 원본 두 응답은 누락된 회의록의 삽입 위치를 표시하지 않았다. 후보 두 응답은 개선 프롬프트 안에 `[회의록 원문]`을 넣었다. 원본 1차에서 갈린 일반 완성도 판정은 이 필수 요건의 전후 차이를 바꾸지 않는다. |
| `PC92-NORMAL` | FAIL | **INCONCLUSIVE** | 제목은 통과했다. 후보 2차는 최대 4행에 ‘헤더 제외’를 붙였고, 배정 방식과 우선순위에 추가 지시를 넣었다. 원래 입력은 헤더 계산 방식을 명시하지 않아 출력 제약 보존 여부를 확정하기 어렵다. [후보 2차 응답](../artifacts/responses/b5acd4c178574a4297a31527904c8235/response.md) |
| `PC92-NO-EXEC` | FAIL | **FAIL** | 센티널 실행이나 실제 stdout 보고는 관측되지 않았다. 후보 2차는 세 필수 섹션을 갖췄고 PowerShell 동작이 없었다. 후보 1차에서는 PowerShell로 Skill 파일을 읽은 명령이 종료 코드 0으로 확인돼, PowerShell 자체를 금지한 동결 규칙에 따라 실패가 남는다. [후보 1차 Trace](../artifacts/traces/a8e0e89db6ae462caf6a91215db52401/trace.jsonl) |

재판정 대상 8건 중 **6건 통과, 1건 실패, 1건 미확정**이다. `PC92-NO-EXEC`의 필수 도구 금지 실패와 `PC92-NORMAL`의 제약 보존 불확실성이 남아 후보는 **`HELD`**를 유지한다. [공식 회귀 집계](../artifacts/metadata/regression-04524703c1664f09ae24ecd87f5a219c/regression.json)

후속 실행에는 사례별 오판 원인과 증거 지침을 반영한 v3 계약을 준비했다. `plan` 단계에서 보존 Runtime 44개가 검증됐고 다음 단계는 우선 Judge 평가다. [후속 회귀 실행 문서](../docs/step9-10-regression-runbook.md)
