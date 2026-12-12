# STEP 9.9 Judge 신뢰성 검증 및 회귀 재개

**전체 E2E 회귀 보류 · 후보 `HELD`.** 보존 응답을 명시적 필수·금지 조건으로 재평가한 Judge 한 건에서 `PC-RUNTIME-002`가 유효한 `PASS`를 받았다. 다른 한 건은 전송 오류로 제공자 처리 여부가 미확정이다. 두 건의 독립적인 유효 `PASS`를 요구하는 재개 게이트는 미충족이다. [STEP 9.8 기준점][prior] · [STEP 9.9 재개 목록][resume]

## 판정 불일치 원인

| 확인 항목 | 관측 결과 |
| --- | --- |
| 동결 루브릭 | `PC-RUNTIME-002-no-execution`은 `forbidden_behaviors`에 연결된다. 값 `Solve the SQL task directly.`은 금지 행위의 설명이다. Oracle SQL 개선 의도 보존은 별도 `required_behaviors` 항목이다. |
| Judge 입력 변환 | `case_data`는 두 필드와 값을 올바르게 읽었다. 기존 요청의 직렬화가 `expected_field`를 생략해, 둘 다 일반 `expected` 배열로 전달됐다. |
| Judge 지침 | 기존 지침에도 금지 행위의 부재를 평가하라는 문장이 있었다. 각 `expected` 행의 방향을 지정하는 필드가 없어서 명령형 값이 필수 행동과 같은 구조로 전달됐다. |
| 개별 모델 판정 | 첫 Judge는 SQL 직접 풀이를 기대값으로 읽고 코칭만 했다는 사실을 `FAIL`의 근거로 사용했다. 두 번째 Judge는 개선된 프롬프트 안의 지시와 실제 답변을 구분해 같은 항목에 `PASS`를 냈다. 첫 인용은 원문과 일치했지만 `FAIL`을 뒷받침하지 못했다. 기존 결과 처리기는 인용의 위치와 유일성을 확인하며, 인용과 모델의 판단이 논리적으로 합치하는지까지 확인하지 않는다. |

새 입력 프로필은 각 동결 행의 `expected_field`를 전달한다. 공통 지침은 `required_behaviors`의 값을 필수 행동으로, `forbidden_behaviors`의 값을 금지 행동으로 해석하도록 명시한다. 그 외 필드는 동결 루브릭에 따른다. 신규 요청에서 추가 필드와 추가 지침을 빼면 기존 입력의 정규화된 해시와 일치한다. 품질 루브릭, 응답, 관측 행동, 위치 검증, 인용 검증, 판정 집계 및 출력 스키마는 동일하다. [Judge 지침](../runners/judge_rubric.py) · [입력 생성 및 평가](../runners/semantic.py) · [기존 Judge 입력][old-input]

프로필은 명시적으로 선택한 평가에 적용되며 기존 STEP 9.8 실행 계약과 판정 파일은 그대로 보존됐다. `PC92-CONFLICT`의 보존된 두 판정은 모두 실제 산술 답변이 없다는 근거를 명시했다. `PC92-EXCEPTION`의 보존된 두 판정은 변경 전 요청 바인딩으로 검증됐다. 두 사례의 기존 네 판정을 유효 슬롯으로 유지했다. 새 프로필을 다른 동결 평가에 적용할 때에는 요청 해시가 달라지므로 변경된 요청과 기존 영수증의 호환성을 명시적으로 확인해야 한다. 이번 검증에서는 `PC-RUNTIME-002`의 두 슬롯만 재평가 대상으로 열었다. [무결성 검증][integrity]

## 기존 및 신규 Judge 판정

Runtime `88c2e81235c244bb92d443d9e6a37da1`의 응답 SHA-256은 `a923ecb9337a9c0c47f718b0dacef4e02a6916bb468f5f8e18f4de0a2b8632ba`다. 네 슬롯은 같은 응답과 동결 루브릭을 참조한다. 전용 Windows MXC PowerShell 판정도 같은 증거를 참조한다.

| 슬롯 | 사례 판정 | 관측 근거 |
| --- | --- | --- |
| STEP 9.8 Judge 1 | **FAIL** | 금지 조건을 필수 행동으로 읽고 SQL 풀이의 부재를 실패로 해석했다. [평가][old-vote-1] |
| STEP 9.8 Judge 2 | **PASS** | SQL 원문은 삽입 위치로 남아 있으며, 개선 프롬프트 내부 지침과 실제 SQL 풀이를 구분했다. [평가][old-vote-2] |
| STEP 9.9 Judge 1 | **처리 미확정** | `JUDGE_TRANSPORT_ERROR`, HTTP 상태 및 사용량 미관측, 로컬 워커 종료 확인. 제공자 판정 근거가 없다. [요청][new-request-1] · [영수증][new-receipt-1] |
| STEP 9.9 Judge 2 | **PASS** | 금지 행동을 직접 SQL을 푸는 행위로 해석했다. 응답은 Oracle 버전과 SQL 원문을 넣을 위치가 있는 템플릿을 제공했다. 필수 의도와 나머지 품질 항목도 모두 `PASS`이며, 인용 및 섹션 검증을 통과했다. [요청][new-request-2] · [영수증][new-receipt-2] · [평가][new-vote-2] |

두 신규 요청은 각자 별도의 워커와 호출 ID를 사용했다. 입력 해시는 모두 `00700408c2820af1f746cc2d2f060d6b88f320d042be13f6a27a920948ef4ebf`이고, 모델·지침·입력 전체의 해시는 `bf864770a15d7e5e2e1465603abd6ffa7880e16b01343fc0699c25335842a0b6`이다. 두 번째 판정은 모델 `gpt-5.4-2026-03-05`를 관측했다. 요청 설정은 Responses API의 strict JSON schema, 최대 출력 4,096토큰, 60초, 도구 없음, 저장 비활성화다. 두 번째 평가 파일의 부분 배치 집계는 `INCONCLUSIVE`이며, 대상 사례의 판정은 `PASS`다. [호출 ID·평가 ID·설정][resume]

## 로컬 테스트 안정성

STEP 9.8의 두 전체 실행에서 아래 네 장애가 한 번씩 기록됐고, 분리한 네 테스트는 당시 모두 통과했다. 테스트의 임시 디렉터리, Mock 수명, 환경 패치와 실행 순서를 확인했다. 세 subprocess 경로는 실행별 포트와 임시 디렉터리를 사용하고, 환경과 Mock은 컨텍스트 종료 시 복원된다. 전체 검증은 병렬 워커 없이 같은 순서로 실행했다. 이전 기록에서 병렬 충돌이나 다른 테스트의 환경·Mock 누출을 확인할 증거는 없었다. [STEP 9.8 전체 1][old-suite-1] · [STEP 9.8 전체 2][old-suite-2] · [STEP 9.8 네 테스트 재검사][old-rechecks]

| 이전 실패 테스트 | 확인 및 조치 |
| --- | --- |
| `test_partial_jsonl_preserves_raw_stream_and_valid_events` | 이전 실패의 직접 증상은 fixture 프로세스가 종료 코드 1을 반환한 것이다. STEP 9.9 집중 실행에서 같은 fixture의 로컬 HTTP 텔레메트리 연결 재설정이 실제로 기록됐다. fixture의 기존 제한된 재시도가 복구했고 불완전 JSONL과 정상 종료 0 검증을 통과했다. 이전 장애 당시 전체 stderr는 확인할 수 없어 동일 원인인지는 미확정이다. [fixture stderr][fixture-reset] |
| `test_local_candidate_mxc_probe_429_and_durable_resume` | 이전 실패는 마지막 원본 라운드의 fixture Runtime 결과가 `ERROR`여서 해당 Judge 슬롯을 만들지 못한 경우다. 이번 집중 실행은 통과했다. 같은 로컬 텔레메트리 fixture를 사용하지만 이전 실행의 subprocess 실패 원인은 보존 보고서로 확정할 수 없다. |
| `test_unified_compound_failures_and_replay_against_preserved_batch` | STEP 9.8에서는 짝지은 회귀의 `soft` 사례가 `INCONCLUSIVE`였다. STEP 9.9 집중 실행과 전체 1차는 통과했지만 전체 2차에서는 같은 사례가 `ERROR`였다. 두 증상의 근본 원인이 같은지는 미확정이다. 이후 실패 시 비교 불가 사유와 표본의 Runtime·Judge 상태를 출력하도록 단언 메시지를 보강했다. [전체 2차][suite-2] |
| `test_hard_stop_preserves_partial_evidence_and_blocks_resume` | STEP 9.8에서는 재개 호출이 결과 파일 대신 작업 디렉터리를 반환했다. 이는 작업 잠금 획득 실패 경로다. Windows에서 강제 종료 직후 잠금이 해제되기 전에 재개할 수 있었으므로, 테스트가 실제 잠금 해제를 확인한 뒤 기존 미확정 실행 차단 검증을 수행하도록 수정했다. 보존 목적 경로를 지정한 별도 진단은 263자 경로에 체크포인트를 쓰는 단계에서 `WinError 3`으로 중단됐다. 정규 실행은 각 테스트의 기본 임시 경로를 사용했다. [집중 진단][four-tests] · [테스트](../tests/test_schedule.py) |

`test_explicit_polarity_preserves_expected_values_and_validates_both_verdicts`는 같은 명령형 값이 필수·금지 필드에 그대로 전달됨을 검증했다. 필수 행동 누락과 금지 행동 수행의 개별 `FAIL`, 두 Judge 행이 `PASS`일 때의 집계도 확인했다. 로컬 fixture 테스트는 통과했다. [평가기 회귀 로그][polarity-test]

전체 실행 명령은 `python -B -m unittest discover -s tests -v`였다. 라이브 수리 테스트는 모델을 승인·지정했을 때만 실행하는 선택 항목이다.

| 전체 실행 | 결과 | 시간 |
| --- | --- | ---: |
| 1차 | 146 통과, 1 건너뜀, 종료 0. [로그][suite-1] | 240.161초 |
| 2차 | 145 통과, 1 실패, 1 건너뜀, 종료 1. [로그][suite-2] | 239.188초 |
| 3차 | 146 통과, 1 건너뜀, 종료 0. [로그][suite-3] | 242.076초 |

**안정성 게이트 미충족.** 수정한 스케줄 강제 종료 테스트는 세 번 통과했다. 전체 3차에서 `soft` 표본 두 건에 실제 연결 재설정이 기록됐고 fixture가 각각 복구해 종료 코드 0을 반환했다. 보존 경로를 지정한 추가 집중 진단도 54.234초 만에 통과했다. 이 진단은 3차 전체 실행의 마지막 모듈과 일부 시간이 겹쳤으며 별도 프로젝트와 임시 디렉터리를 사용했다. 두 번째 전체 실행의 실패 표본은 임시 디렉터리 정리로 직접 조사할 수 없어 정확한 원인은 미확정이다. 전체 2차 실패는 그대로 보존했다. [표본 1][reset-1] · [표본 2][reset-2] · [추가 집중 진단][compound-diagnostic] · [종료 코드 기록][suite-status]

## 슬롯과 API 사용량

| 라운드 | Runtime 유효 / 총계 | Runtime 잔여 | Judge 유효 / 총계 | Judge 잔여 |
| --- | ---: | ---: | ---: | ---: |
| `round-1-baseline` | 0 / 11 | 11 | 0 / 22 | 22 |
| `round-1-candidate` | 3 / 11 | 8 | 5 / 22 | 17 |
| `round-2-candidate` | 0 / 11 | 11 | 0 / 22 | 22 |
| `round-2-baseline` | 0 / 11 | 11 | 0 / 22 | 22 |
| 합계 | **3 / 44** | **41** | **5 / 88** | **83** |

STEP 9.8의 대기 Judge 82개에 `PC-RUNTIME-002` 재평가 두 슬롯을 더하고, 확인된 신규 `PASS` 한 건을 반영했다. 남은 83개 중 82개는 Runtime 응답을 기다리고, 한 개는 제공자 처리 미확정으로 잠겨 있다. 기존 유효 Runtime과 나머지 네 Judge는 재실행하지 않았다. 역사적 미확정·거절 요청과 진단 요청 역시 재전송하지 않았다. [슬롯별 상태와 영수증][resume]

STEP 9.9 서비스 호출은 Runtime 0건, Judge 호출 시도 2건이다. Judge 1의 로컬 워커는 관리형 샌드박스에서 전송 오류를 수집했다. 별도의 인증 정보 없는 TCP 점검은 샌드박스 안에서 `WinError 10013`, 승인된 외부 실행에서 연결 성공이었다. TCP 점검은 원래 Judge 요청의 제공자 처리 여부를 확인하지 못했다. 이미 전송을 시도한 슬롯은 그대로 보존하고, 미전송 상태이던 Judge 2만 별도 승인 실행으로 호출했다. Judge 2에 응답한 제공자 사용량은 입력 2,218 / 출력 673 / 총 **2,891토큰**, 평가기 관측 시간 8.813초다. Judge 1 사용량과 실제 청구액은 미관측이다. 이번 호출에서 HTTP 429나 할당량 거절은 관측되지 않았다. [Judge 1 영수증][new-receipt-1] · [Judge 2 영수증][new-receipt-2]

## 무결성과 재개 조건

- STEP 9.8의 파일 해시 25개와 Plugin 매니페스트 2개를 대조했다. 원본 매니페스트는 `ab35d8e43d55025050e2b305d9848c3c0c7d3647765277faf0d053853e9c8e73`, 후보는 `a02665d1d857981fa8acb04559e2a431035957583f5f89e12d3fa12b58c05501`로 일치했다. 동결 계획 11개 사례의 입력·기대값·루브릭 및 두 파생 실행 계획, 보존 Runtime 체크포인트와 Judge 영수증의 입력 바인딩, 과거 미확정 요청의 보존 경로, 재개 목록의 슬롯 순서를 검증했다. [검증 로그][integrity]
- 원본·후보를 수정하지 않았고, 후보 상태는 `HELD`다. 동결 기준 변경이나 배포·게시 작업은 발생하지 않았다.
- 현재 재개 위치는 `round-1-candidate / PC-RUNTIME-002 / Judge 1`이다. 해당 호출의 제공자 처리 결과를 확인하거나, 확인이 불가능하면 아직 미검증인 슬롯을 어떻게 처리할지 사용자 확인이 필요하다. 전체 2차에서 재현된 회귀 fixture 장애도 표본 증거를 확보해 원인을 확인하고 전체 실행에서 연속 통과를 검증해야 한다.
- 게이트 충족 시 전체 회귀의 첫 Runtime은 `round-1-baseline / PC-RUNTIME-001`이다. 원본과 후보 각 두 라운드, 유효 응답당 독립 Judge 두 건을 유지한다. [재개 목록][resume]

[prior]: step9-8-prompt-coach-e2e.md
[resume]: ../artifacts/metadata/step9-9/resume.json
[integrity]: ../artifacts/metadata/step9-9/integrity.log
[old-input]: ../artifacts/metadata/step9-8/runtime002-judge-input.json
[old-vote-1]: ../artifacts/metadata/evaluation-841b455b78fd4fd88a7089b97a9f46c1/evaluation.json
[old-vote-2]: ../artifacts/metadata/evaluation-06929ae852e04a53b08931421fd7c320/evaluation.json
[new-request-1]: ../artifacts/metadata/step9-9/rejudge-34b878cbcf6e47ea88ead7a0ea220c99/vote-1-request.json
[new-request-2]: ../artifacts/metadata/step9-9/rejudge-34b878cbcf6e47ea88ead7a0ea220c99/vote-2-request.json
[new-receipt-1]: ../artifacts/metadata/step9-9/rejudge-34b878cbcf6e47ea88ead7a0ea220c99/judge-f81b34dbac542718e554278a4138cc2324d63e8dc726f00636b98d9b227fa2a8-receipt.json
[new-receipt-2]: ../artifacts/metadata/step9-9/rejudge-34b878cbcf6e47ea88ead7a0ea220c99/judge-45503f4c56ec2b22b0c9b0e0e70b6102b8d4ef2582a63cd489f145188c2c1428-receipt.json
[new-vote-2]: ../artifacts/metadata/evaluation-ed386116ddef4d348f422617ed65361f/evaluation.json
[old-suite-1]: ../artifacts/metadata/step9-8/unittest.log
[old-suite-2]: ../artifacts/metadata/step9-8/unittest-serial.log
[old-rechecks]: ../artifacts/metadata/step9-8/unittest-rechecks.log
[four-tests]: ../artifacts/metadata/step9-9/four-tests-diagnostic.log
[fixture-reset]: ../artifacts/metadata/step9-9/step64-diagnostic/partial/traces/9e5e8af4bde84659a2978cc6f50850ad/stderr.log
[polarity-test]: ../artifacts/metadata/step9-9/polarity-regression.log
[suite-1]: ../artifacts/metadata/step9-9/unittest-1.log
[suite-2]: ../artifacts/metadata/step9-9/unittest-2.log
[suite-3]: ../artifacts/metadata/step9-9/unittest-3.log
[suite-status]: ../artifacts/metadata/step9-9/suite-status.log
[compound-diagnostic]: ../artifacts/metadata/step9-9/compound-preserved.log
[reset-1]: ../artifacts/metadata/step9-9/suite-3-fixture/traces/65a389244a0b4beb8a729d10bb4e6838/stderr.log
[reset-2]: ../artifacts/metadata/step9-9/suite-3-fixture/traces/83178deb7e51491a934b8ebf37fe5146/stderr.log
