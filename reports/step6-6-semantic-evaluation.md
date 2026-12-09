# STEP 6.6 독립 의미 평가와 보고서

**구현 및 로컬 통제 검증 `PASS`.** 별도 평가 CLI가 동결 계획과 기존 실행 증거를 읽고 평가 ID별로 결과를 보존한다.

## 선행 단계

| 단계 | 실제 코드와 검증 기록 |
| --- | --- |
| 6.1 완료 | `PlanRef`와 `EvidenceRef`의 버전·바이트 해시 계약, 승인 계획 변조 거부 및 STEP 4·5 보존 기록 재생을 확인했다. [계약](../docs/step6-1-contract.md) · [검증](../artifacts/metadata/step6-1-verification/verification.json) |
| 6.2 완료 | 두 대상의 정적 인벤토리와 매니페스트 검증을 확인했다. 등록 테스트에서 경로 이탈·링크·깨진 참조·파일 변조 거부를 재검증했다. [검증](step6-2-registration.md) |
| 6.3 완료 | 출처와 기대값에 연결된 초안 어댑터, 필수 커버리지 및 미승인 초안의 동결 차단을 확인했다. [검증](step6-3-draft-generation.md) |
| 6.4 완료 | 실행 프로필, 증거 인덱스, 종료 확인과 복구 기록을 확인했다. 자식 프로세스와 루프백 텔레메트리 회귀 테스트를 다시 실행했다. [검증](step6-4-execution-evidence.md) |
| 6.5 완료 | 결정적 판정, 오류 분류와 예산 통제 테스트를 다시 실행했다. 기존 실모델 smoke는 Windows QA 전용 홈 미설정으로 차단됐고 모델 시작은 0건이었다. [검증](step6-5-deterministic-validation.md) |

변경 전 전체 테스트 81개가 통과했다. STEP 6.6의 직접 선행 조건인 6.3~6.5에 로컬 착수 차단은 없었다.

## 평가 계약

`--mode evaluate`는 승인 계획 ID와 배치가 기록한 계획 SHA-256을 확인한다. 동결 데이터셋, 사용자 입력, 기대값, 단언 및 출처 해시를 대조한다. 평가 가능한 시도는 배치·계획·케이스를 실행 프로필과 연결하고 인덱스의 응답·trace·텔레메트리 바이트를 검증한다. 같은 시도의 원본·실행 무결성, 정상 종료, 응답 및 직접 주입이 확인된 경우에 의미 기준을 평가한다.

평가 프롬프트와 루브릭은 버전 1을 기록한다. 프롬프트 SHA-256, 케이스별 루브릭 SHA-256, 요청 모델과 관측 모델을 기록한다. 평가 지침과 JSON으로 인용한 Plugin 응답·출처·입력은 별도 필드로 전달한다. 기준별 판정은 동결 출처와 응답의 검증된 바이트 범위를 참조한다. 응답이 관측 가능한 시도에서 판정 근거를 확인할 수 없으면 `INCONCLUSIVE`로 기록한다. 실행 차단으로 평가 입력이 없는 시도는 `NOT_OBSERVABLE`을 유지한다.

평가 시도는 새 디렉터리에 시작·종료 기록과 보고서를 작성한다. 명시적 재평가는 이전 평가와 동일 배치·계획·실행 증거에 연결된다. 평가 결과가 상충하면 해당 기준은 `INCONCLUSIVE`다. 두 판정은 각각의 평가 ID에서 확인할 수 있다. 기존 배치의 결과, 시도별 결정적 판정, 기대값은 원래 증거에 보존된다.

## 검증 결과

| 확인 항목 | 관측 결과 |
| --- | --- |
| 전체 회귀 | `python -B -m unittest discover -s tests -v` 종료 코드 0, 총 85개 통과 |
| STEP 6.6 검증 | `python -B -m unittest discover -s tests -p test_semantic.py -v` 종료 코드 0, 전용 테스트 4개 통과 |
| 실행 차단과 계획 검증 | CLI 실행 불가 배치의 결정적 `BLOCKED`와 의미 `NOT_OBSERVABLE`을 기록했다. 배치와 일치하지 않는 승인 ID는 `PLAN_CHANGED`로 거부했다. |
| 평가 오류와 재평가 | 평가 인증 미설정은 종료 코드 2 및 `JUDGE_AUTH_UNAVAILABLE`이었다. 별도 CLI 재평가가 동일 실행 ID와 증거 해시를 사용했다. 결정적 `PASS`와 fixture 의미 `FAIL`을 함께 기록했고, 최초 평가 기록과 실행 증거를 그대로 유지했다. |
| 인용과 평가 지시 | 자식 프로세스의 실제 출력에 자기평가와 판정 변경 지시를 넣었다. 평가 입력에서 이 텍스트가 인용 데이터 필드에 있음을 확인했다. 존재하지 않는 인용 및 복사본의 응답 변조는 각각 `CITATION_UNVERIFIABLE`, `EVIDENCE_CHANGED`와 함께 `INCONCLUSIVE`였다. |
| 판정 불일치 | 동일 기준의 fixture `FAIL` 및 `PASS`를 평가 ID와 함께 남겼다. 최신 기준 판정은 `JUDGES_DISAGREE / INCONCLUSIVE`였다. |
| 사용량과 무결성 | 통제 실행에서 관측한 입력 토큰 2개와 출력 토큰 4개를 기록했다. fixture 평가 토큰과 비용은 `NOT_OBSERVABLE`이었다. 원본·데이터셋·기존 실행 증거 등 보호 대상 1,504개에서 변경과 누락이 모두 0건이었다. |

[전체 테스트 로그](../artifacts/metadata/step6-6-verification/unittest.log) · [전용 테스트 로그](../artifacts/metadata/step6-6-verification/semantic.log) · [평가 기록 요약](../artifacts/metadata/step6-6-verification/evaluation-summary.json) · [재평가 보고서 예시](../artifacts/metadata/step6-6-verification/confirmed/artifacts/metadata/evaluation-43812dae75544e2ea64daa9819636b86/report.md) · [보호 대상 SHA-256 재검사](../artifacts/metadata/step6-6-verification/protected.json)

검증에는 로컬 자식 프로세스와 루프백 텔레메트리, 파일 기반 평가 어댑터를 사용했다. OpenAI 평가 어댑터는 키 미설정 오류 경로까지 검증했다. 신규 실모델 호출은 0건이며, 실모델의 판정 품질과 응답 내 평가 지시에 대한 실제 동작, ChatGPT Host QA는 미검증이다.
