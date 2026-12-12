# STEP 8 최종 보고서 · Auto Repair Loop

2026-12-11 · Codex CLI Runtime QA

## 구현

| 단계 | 처리 및 보존 증거 |
| --- | --- |
| 8.1 실패 분석 | 동결 계획과 실제 Runtime 증거를 재검증해 실패를 분류한다. 자동 수정에는 등록된 Skill의 동결된 링크와 누락을 확인할 수 있는 실행 증거가 필요하다. |
| 8.2 후보 수정 | 도구 없는 실모델에 확인된 원인과 Skill 지침을 전달한다. 허용된 변경은 근거가 있는 누락 Markdown 참조 추가다. 부모를 검증하고 별도 작업공간에 후보를 생성하며 변경 전후 해시와 패치를 보존한다. |
| 8.3 회귀 테스트 | 부모와 후보를 실제 Runtime에서 두 차례씩 실행한다. 실행 순서를 번갈아 적용하고 응답마다 두 번 판정한다. 실행 환경이 관측되고 동일하며, 필수 케이스가 모두 통과하고 비교가 안정적일 때 검증을 통과한다. |
| 8.4 반복 제어 | 동결 계획을 실행해 시작하며, 안정적인 개선이 있고 남은 실패에 수정 근거가 있는 경우 후보를 부모로 삼아 계속한다. 수정은 최대 3회다. 동결 케이스의 Runtime 재시도는 별도 계수다. 각 반복의 원인, 버전, 패치, 실행과 판정 증거, 종료 사유를 로컬에 저장한다. |

루프는 모든 필수 QA·회귀 통과, 수정 한도, 동일 실패 집합 또는 동일 후보 해시, 개선 없음 또는 개선 불확실, 신규 회귀, 예산 초과, 실행 환경 오류, 무결성 위반, 수정 근거 부족에서 끝나거나 보류된다. 검증된 후보의 `PENDING_APPROVAL` 상태는 로컬 영수증에 기록된다. 승인과 배포는 별도 작업이다.

공유 예산은 Runtime과 수정·판정 모델 호출에 적용한다. 기본값은 1,800초와 관측 토큰 300,000개다. 금액 한도를 설정하면 청구 단가를 확보할 수 없는 호출 앞에서 보류한다. 종료 정리와 증거 저장 때문에 실제 프로세스 종료 시각은 작업 마감 시각을 넘길 수 있다.

## 실제 Runtime 통합 검증

최종 실행은 수정 1회, Runtime 재시도 0회로 `PENDING_APPROVAL`에 도달했다. 합성 Plugin의 원본 버전은 `0.0.1`이며, 후보 `0.0.1+repair-e3f37b3675a341ec9deb1fddaddcf7c9`는 `skills/repair-fixture/references/readiness.md` 139바이트를 추가했다. 초기 분석은 Skill의 동결된 원문 링크와 실제 Runtime의 격리 작업공간 파일 목록에서 누락을 확인했다. [루프 영수증][live-loop] · [실패 분석][live-analysis] · [후보 패치][live-diff]

| 필수 케이스 | 비교 1 원본 → 후보 | 비교 2 원본 → 후보 | 최종 |
| --- | --- | --- | --- |
| `ready` · 참조 복구 | FAIL → PASS | FAIL → PASS | PASS · 안정적 |
| `control` · 기존 응답 회귀 | PASS → PASS | PASS → PASS | PASS · 안정적 |

Codex CLI `0.175.0`에서 Runtime 실행 10회, 독립 판정 18회, 수정 모델 호출 1회를 관측했다. Runtime 모델은 `gpt-6.2-sol`, 판정 모델은 `gpt-5.4-2026-03-05`, 수정 모델은 `gpt-5.4-mini-2026-03-17`로 기록됐다. 소요 시간은 약 133초, 관측 사용량은 141,922토큰이다. 청구 금액은 관측할 수 없었다. [회귀 보고서][live-regression] · [실제 호출 및 예산 기록][live-loop]

최종 회귀 보고서는 원본 및 후보의 소스, 메타데이터, 데이터셋, 작업공간 Skill 무결성을 모두 `PASS`로 기록했다. 별도 감사에서 동결 입력의 해시와 최종 실행의 증거 참조 1,674곳을 재검증했으며, 이번 실행 산출물에서 구성된 인증 키 값이 검출된 파일은 0개였다. [증거 감사][audit]

## 보류 확인

| 실행 | 결과 |
| --- | --- |
| 제한된 Windows 환경의 Runtime 준비 실패 | `RUNTIME_ENVIRONMENT_ERROR`. Runtime을 시작하지 못했으며 수정 0회로 보류됐다. [실행 증거][host-held] |
| PowerShell 기반 필수 읽기 확인 | 실제 실행에서 `0x8009001D` PowerShell 초기화 오류를 관측했다. 파일 누락이 명령 실패의 원인이라는 증거를 확보할 수 없어 수정 0회로 보류됐다. [실행 증거][powershell-held] |
| 판정 인용의 원문 검증 실패 | 실제 판정 중 일부 인용을 응답 증거에서 검증할 수 없었다. 수정 0회로 보류했다. 이후 판정 프롬프트의 인용 규칙을 명확히 했다. [실행 증거][citations-held] |
| 후보 응답은 통과했으나 비교 결과가 흔들린 실행 | 참조 복구는 확인됐다. 원본의 도구 사용 여부가 실행마다 달라 두 필수 케이스의 품질 비교가 불안정했고, 후보는 `QUALITY_IMPROVEMENT_UNCONFIRMED`로 보류됐다. [실행 증거][unstable-held] |
| 청구 한도 1 µUSD 설정 | `runtime_price_unobservable`. 가격을 확보할 수 없어 유료 호출 전에 보류했다. [실행 증거][budget-held] |

실제 승인 검증의 범위는 누락 문서 1개를 복구한 합성 Plugin이다. 운영 Plugin을 상대로 한 수정, 2·3회차까지 이어지는 실모델 수정, ChatGPT Host QA는 이번 실행 범위 밖이다.

로컬 테스트 125개 중 124개가 통과했고, 모델 환경 변수를 별도로 사용하는 선택 실행 1개를 건너뛰었다. 최초 전체 실행에서는 케이스 실행 수 제한 테스트 1개가 실패했다. 해당 테스트를 단독으로 재실행했고, 실제 Runtime 통합 검증을 마친 뒤 전체 모음을 다시 실행해 통과를 확인했다. [최초 실행][initial-tests] · [개별 재검증][retest] · [최종 전체 실행][final-tests]

## 재현

```powershell
python -B artifacts/metadata/step8-4-verification/live_fixture.py --explicit-input
python -B -m unittest discover -s tests -v
```

실모델 검증은 운영 Plugin과 분리된 합성 Plugin 패키지, 후보 및 증거 디렉터리를 사용한다. 재현 스크립트는 전용 Windows QA Codex 홈과 제공자 인증 환경을 사용하며, 실제 Runtime을 호출하기 전에 동결한 기대값과 루브릭을 재사용한다. 운영 명령과 옵션은 [README](../README.md#step-84-auto-repair-loop)에 있다.

[live-loop]: ../artifacts/metadata/step8-4-verification/live-explicit-input/artifacts/metadata/auto-repair-e64bd72c90744c379e67b3d2d5cd15e9/auto-repair.json
[live-analysis]: ../artifacts/metadata/step8-4-verification/live-explicit-input/artifacts/metadata/analysis-842cf7b2f1db4ea587b2eae743ed779c/failure-analysis.json
[live-diff]: ../artifacts/metadata/step8-4-verification/live-explicit-input/artifacts/metadata/repair-e3f37b3675a341ec9deb1fddaddcf7c9/changes.diff
[live-regression]: ../artifacts/metadata/step8-4-verification/live-explicit-input/artifacts/metadata/regression-924261801d1444b8b92580c4d05f7b4d/regression.json
[audit]: ../artifacts/metadata/step8-4-verification/audit.json
[host-held]: ../artifacts/metadata/step8-4-verification/live/artifacts/metadata/auto-repair-e735e9fa0d53428ebdbaf68e020096d4/auto-repair.json
[powershell-held]: ../artifacts/metadata/step8-4-verification/live/artifacts/metadata/auto-repair-ffecf4d811604ab888cbb0f08a7cf6b9/auto-repair.json
[citations-held]: ../artifacts/metadata/step8-4-verification/live-staged-reference/artifacts/metadata/auto-repair-f513ec714a534a15b6e111d1f25b7a55/auto-repair.json
[unstable-held]: ../artifacts/metadata/step8-4-verification/live-staged-reference/artifacts/metadata/auto-repair-66309b5522b649c89783d0507b02ca94/auto-repair.json
[budget-held]: ../artifacts/metadata/step8-4-verification/live-staged-reference/artifacts/metadata/auto-repair-ae6b2e297e5645aca1880c78c72164d1/auto-repair.json
[initial-tests]: ../artifacts/metadata/step8-4-verification/unittest.log
[retest]: ../artifacts/metadata/step8-4-verification/case-limit-retest.log
[final-tests]: ../artifacts/metadata/step8-4-verification/unittest-final.log
