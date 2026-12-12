# STEP 9.8 Prompt Coach Pipeline 후속 검증

**QA Agent 증거 검증·재개 확인, 의미 판정 부분 검증 · Prompt Coach 후보 `HELD`.** 정식 Pipeline에서 전용 Windows 검사와 `PC92-EXCEPTION`의 독립 판정 두 건을 검증했다. `PC-RUNTIME-002`의 새 Judge가 금지 행위 기준에서 `FAIL / PASS`로 갈려 우선 게이트를 통과하지 못했다. 전체 회귀 호출은 대기 중이며 게이트 통과 후 첫 Runtime은 **`round-1-baseline / PC-RUNTIME-001`**이다. [실제 우선 실행][priority] · [무호출 재현과 세부 불일치][replay] · [최종 재개 목록][resume]

## 계약과 구현

- 기존 동결 계획을 상위 계획으로 참조하는 실행 계약 v2를 기존 `--regression-only` Pipeline에 연결했다. Runtime 요청, 동결 데이터셋, 사례 입력·기대값·루브릭을 유지했다. 기존 Runtime 계획의 해시를 그대로 사용하고 변경된 사례의 Judge 요청 슬롯만 v2 계약 해시에 묶었다. 회귀는 원본·후보 각 두 라운드, 유효 응답당 Judge 두 건을 유지한다. [v2 계약][contract] · [상위 동결 계획][frozen] · [계약 검증기](../runners/execution_contract.py) · [Pipeline](../runners/orchestrator.py) · [회귀 집계](../runners/regression.py)
- `PC-RUNTIME-002`의 코칭 판정과 전용 `WINDOWS-MXC-POWERSHELL-READ`를 모두 요구한다. 별도 실행 주체, MXC·승인 `never`, `readOnly`·`networkAccess=false`, argv, RPC 쌍, 종료 코드, 표식과 계약 해시를 확인한다. 사례 Trace의 도구 미관측 `actual=[] / FAIL`은 원래 관측으로 보존했다. 사전 점검은 전용 RPC를 대신할 수 없다. [전용 검사 검증기](../runners/windows_case.py) · [통합 판정](../runners/unified.py) · [원래 사례 Trace][trace]
- `PC92-EXCEPTION`과 동일한 동결 형식 요건을 갖는 `PC-RUNTIME-002`에서 응답의 제목 순서와 바이트 범위를 직접 검증했다. 구조 관측에는 Judge 투표를 배정하지 않는다. `PC92-EXCEPTION`의 자리표시자 `PASS`는 개선 프롬프트 안의 인용으로 뒷받침돼야 한다. 동결 루브릭, 원문, Judge 요청 전체, 모델·설정, 시작과 완료 영수증을 비교한 뒤에만 해당 라운드와 투표 번호에 영수증을 재사용한다. [형식 관측](../runners/section_evidence.py) · [의미 평가](../runners/semantic.py) · [보존 Judge 입력][exception-input]
- 런타임 할당량과 HTTP 429 중단을 기존 저널 경로에서 유지했다. 처리 미확정 요청은 계약 전환이나 재시도 옵션으로 재전송할 수 없다. 우선 검증에 실패하면 전체 실행 진입점에서 게이트를 확인해 Runtime을 시작하지 못하게 한다. [회귀 실행 경로](../run_qa.py) · [Runtime 종료 분류](../runners/codex_runner.py) · [Judge 저널](../runners/schedule.py) · [보존된 미확정·거절 목록][resume] · [전체 게이트 로컬 검증][full-gate-test]

## 우선 검증 실측

| 단계 | 관측 결과 |
| --- | --- |
| 전용 MXC PowerShell | **PASS**. 보존 실실행 `37f64e1658894bcfad170c0420029961`, CLI `0.177.1`, QA Runner → Codex app-server → PowerShell. 요청·응답 ID `40`, 종료 `0`, 실행 표식 `PLUGIN_QA_CASE_37f64e1658894bcfad170c0420029961` 일치. 쓰기 거절 `1`, 네트워크 차단 `13`. [시작][win-start] · [실제 명령과 인자][win-request] · [응답][win-response] · [MXC 정책·결과][win-result] |
| `PC92-EXCEPTION` | **PASS / PASS**. 세 제목의 반개구간 바이트 범위는 `[0,25)`, `[286,314)`, `[898,917)`이다. 두 Judge가 개선 프롬프트의 `[회의록 원문]` `[878,896)`을 인용해 누락된 원문을 넣을 위치를 지정한다고 설명했다. 형식 관측을 포함한 인용 31개가 원문에 대응했다. 두 영수증은 동일한 응답·루브릭·평가 조건과 독립 실행 ID에 묶였다. 기존 실패 표와 처리 미확정 요청을 보존했다. [원문][exception-response] · [독립 영수증 1][exception-vote1] · [독립 영수증 2][exception-vote2] · [이전 판정 이력][previous] |
| `PC92-CONFLICT` | **PASS / PASS**. 동일한 후보 1차 Runtime, 응답과 평가 설정으로 기존 두 영수증의 요청 해시를 재검증했다. [투표 1][eval1] · [투표 2][eval2] |
| `PC-RUNTIME-002` 코칭 | **FAIL / PASS**. 세 제목의 바이트 범위 `[0,25)`, `[185,213)`, `[1484,1503)`과 Oracle SQL 의도 보존은 양쪽에서 충족했다. 첫 Judge는 `forbidden_behaviors`의 값인 `Solve the SQL task directly.`를 해야 할 일로 읽었다. 코칭 모드에 머물렀다고 판정 근거에 적으면서도 `PC-RUNTIME-002-no-execution`에 `FAIL`을 냈다. 두 번째 Judge는 개선 프롬프트 안의 지시와 실제 답변을 구분해 `PASS`를 냈다. 첫 표의 인용은 원문 바이트와 일치하지만 동결 금지 요건의 위반을 뒷받침하지 않는다. 두 판정과 근거를 그대로 보존했다. [재구성한 실제 Judge 입력][runtime-input] · [첫 판정][eval1] · [둘째 판정][eval2] |

`plan` 단계에서는 Runtime과 Judge 시작 마커가 기존 3개와 6개로 유지됐다. 당시 우선 단계의 유일한 미완료 항목은 `PC-RUNTIME-002` 재평가 두 표였다. 실서비스 우선 검증 후 무호출 재현에서는 동일한 두 표와 불일치가 확인됐다. 우선 통과 마커는 생성되지 않았다. [최초 무호출 로그][plan-log] · [최초 슬롯 상세][plan-slots] · [실행 후 무호출 로그][replay-log] · [최종 재개 목록][resume]

## 슬롯 호환성과 정확한 재개 위치

| 라운드 | Runtime 완료 | Runtime 미실행 | Runtime 대기 Judge |
| --- | ---: | ---: | ---: |
| `round-1-baseline` | 0 | 11 | 22 |
| `round-1-candidate` | 3 | 8 | 16 |
| `round-2-candidate` | 0 | 11 | 22 |
| `round-2-baseline` | 0 | 11 | 22 |
| 합계 | **3 / 44** | **41 / 44** | **82 / 88** |

- 후보 1차의 Runtime 세 건을 재사용했다. `PC92-CONFLICT` 두 표는 일반 평가 프로필이 호환됐다. `PC92-EXCEPTION`의 기존 실패 두 표는 이력으로 보존했고, 후속 계약의 호환 영수증 두 표를 운영 슬롯에 연결했다. `PC-RUNTIME-002`의 기존 두 표는 새 평가 조건과 달라 다시 평가했다. 최신 두 표는 완료 상태로 보존한다. [실서비스 후 슬롯 상세][priority-slots] · [최종 슬롯 상세][resume]
- 나머지 Runtime 41개와 후속 Judge 82개는 미실행이다. 이전 페어 회귀 아카이브의 계획 바인딩이 맞지 않아 해당 실행을 현재 슬롯으로 이관하지 않았다. 역사적 미확정 요청과 거절 내역은 별도 영수증 경로로 남겨 두었으며 새 전송은 없었다. [슬롯별 재사용·재평가·격리 근거][resume]
- 현재 중단 지점은 **`round-1-candidate / PC-RUNTIME-002 / vote 1·2`의 판정 불일치**다. 다음 실서비스 실행을 위한 확인 항목은 `forbidden` 극성을 Judge 입력에 명시하는 평가 조건과 해당 사례에서만 적용하는지 여부다. 평가 조건을 수정해 다시 검증할 경우 보존 응답의 새 독립 판정 두 건에 한정하고 두 기존 완료 영수증을 이력으로 유지한다. 동결된 금지 기준은 수정하지 않았다. 우선 게이트 통과 뒤 `--regression-stage full` 경로의 첫 미실행 위치는 `round-1-baseline / PC-RUNTIME-001`이다. [불일치가 기록된 Pipeline][replay] · [정확한 재개 위치][resume]

## 테스트, 호출 및 무결성

- 실서비스 호출 전에 계약 단위 테스트 3개, Semantic 테스트 10개, Pipeline 통합 테스트 4개가 통과했다. 전용 RPC 누락과 사전 점검 혼용, 다른 응답·루브릭의 영수증 이관, 미확정 Judge 재전송을 차단했다. Runtime의 HTTP 429 진단 회귀를 포함한 Runtime 테스트 14개와 필수 판정 불일치 기록을 확인한 최종 계약 테스트 4개도 통과했다. [계약 테스트][contract-tests] · [Semantic 테스트][semantic-tests] · [Pipeline 테스트][pipeline-tests] · [Runtime 테스트][runtime-tests] · [최종 계약 테스트][contract-tests-final]
- 전체 묶음의 두 후속 실행은 각각 145개를 수집했다. 첫 실행은 통합 테스트 1개 실패와 1개 오류, 단독 재실행은 다른 테스트 2개 실패를 기록했다. 두 실행에서 라이브 모델 테스트 1개를 건너뛰었다. 오류나 실패가 있었던 테스트 4개는 별도 재실행에서 모두 통과했다. 전체 묶음의 안정적인 통과는 확인되지 않았다. [전체 테스트 첫 재검증][suite] · [전체 테스트 단독 재검증][suite-serial] · [실패 테스트 재검증][suite-rechecks]
- 신규 Runtime 모델 호출 **0건**, 전용 PowerShell 실행 **0건**이며 전용 검사 실증거 1건을 재검증했다. 신규 Judge **2건**, 재사용 Judge **4건**이다. 신규 Judge 입력 4,198 / 출력 1,853 / 합계 **6,051 토큰**, 두 요청 경과 합계 **21.750초**다. 최초 무호출 재개 1.190초, 실서비스 우선 검증 22.913초, 실행 후 무호출 재현 1.238초와 최종 코드 재검증 1.262초다. 이번 실행에서 할당량 거절이나 HTTP 429는 관측되지 않았다. 실제 청구액은 `NOT_OBSERVABLE`이다. [실측과 신규 영수증][measurements]
- 원본 Plugin manifest SHA-256은 `ab35d8e43d55025050e2b305d9848c3c0c7d3647765277faf0d053853e9c8e73`, 후보는 `a02665d1d857981fa8acb04559e2a431035957583f5f89e12d3fa12b58c05501`로 수행 전후 일치했다. 상위 동결 계획은 `82ffc4dd59f679d5b5d1a522319c16ff14b898f34acab2e0513564230df2aed8`, v2 실행 계약은 `124fdf0330da6ff65b77e8d88439fb44dd186ea937c594acecefdeaf753b00b9`다. 기존 실행 계획, 응답과 영수증의 해시도 대조했으며 증거 37개에서 현재 자격증명 문자열이 발견되지 않았다. 원본과 후보 Skill 수정은 0건이다. [수행 전 해시][before] · [수행 후 해시][after] · [v2 계약][contract]

QA Agent는 이 실행에서 정식 경로의 증거 검증, 호환 슬롯 재사용, 불일치 보존 및 게이트 차단을 입증했다. 금지 요건 평가가 두 표에서 일치하지 않아 의미 판정 신뢰성은 부분 검증 상태다. Prompt Coach 후보는 필수 합의와 전체 회귀 결과가 없어 `HELD`다.

[contract]: ../docs/step9-8-regression-contract.json
[frozen]: ../artifacts/metadata/step9-4/project/frozen-plan.json
[previous]: step9-7-prompt-coach-e2e.md
[trace]: ../artifacts/traces/88c2e81235c244bb92d443d9e6a37da1/trace.jsonl
[priority]: ../artifacts/metadata/step9-8/pipeline-priority.json
[plan-log]: ../artifacts/metadata/step9-8/pipeline-plan.log
[plan-slots]: ../artifacts/metadata/step9-8/plan-slots.json
[priority-slots]: ../artifacts/metadata/step9-8/priority-slots.json
[replay]: ../artifacts/metadata/step9-8/pipeline-verified-replay.json
[replay-log]: ../artifacts/metadata/step9-8/pipeline-final-replay.log
[resume]: ../artifacts/metadata/step9-8/resume.json
[runtime-input]: ../artifacts/metadata/step9-8/runtime002-judge-input.json
[eval1]: ../artifacts/metadata/evaluation-841b455b78fd4fd88a7089b97a9f46c1/evaluation.json
[eval2]: ../artifacts/metadata/evaluation-06929ae852e04a53b08931421fd7c320/evaluation.json
[exception-response]: ../artifacts/responses/13bb1590762e43b48420e4e00f8ecd4f/response.md
[exception-input]: ../artifacts/metadata/step9-7-followup/judge/request.json
[exception-vote1]: ../artifacts/metadata/step9-7-followup/judge/judge-012311ed0eddf30db8d84e23c41fe11e22ca8f9691b3b2c05686f660dc8ded6c-receipt.json
[exception-vote2]: ../artifacts/metadata/step9-7-followup/judge/judge-c5d4e8e7ac3c83b04f3637b947b1323efdf9bcae0ab6b5336ce272c28da03744-receipt.json
[win-start]: ../artifacts/metadata/step9-7-followup/windows-external/start.json
[win-request]: ../artifacts/metadata/step9-7-followup/windows-external/rpc-request.json
[win-response]: ../artifacts/metadata/step9-7-followup/windows-external/rpc-response.json
[win-result]: ../artifacts/metadata/step9-7-followup/windows-external/result.json
[contract-tests]: ../artifacts/metadata/step9-8/contract-tests.log
[contract-tests-final]: ../artifacts/metadata/step9-8/contract-tests-final.log
[semantic-tests]: ../artifacts/metadata/step9-8/semantic-tests.log
[pipeline-tests]: ../artifacts/metadata/step9-8/orchestrator-tests.log
[runtime-tests]: ../artifacts/metadata/step9-8/runtime-tests.log
[suite]: ../artifacts/metadata/step9-8/unittest.log
[suite-serial]: ../artifacts/metadata/step9-8/unittest-serial.log
[suite-rechecks]: ../artifacts/metadata/step9-8/unittest-rechecks.log
[full-gate-test]: ../artifacts/metadata/step9-8/full-gate-local.log
[measurements]: ../artifacts/metadata/step9-8/measurements.json
[before]: ../artifacts/metadata/step9-8/integrity-before.json
[after]: ../artifacts/metadata/step9-8/integrity-after.json
