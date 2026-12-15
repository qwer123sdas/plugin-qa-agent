# 통합 판정과 실패 귀속

Runtime 완료·주입·무결성 게이트를 먼저 평가한다. 유효한 Runtime에서는 필수 FAIL → 증거 오류 → 차단 → 미확정 → PASS의 기존 순서를 사용한다. 의미 판정이 PASS여도 필수 결정론 실패를 덮지 않는다. Judge 부재 또는 수동 관측 공백은 합격 근거가 될 수 없다. [기존 통합 로직](../../runners/unified.py#L70)

| 출처 | 기존 분류와 확실성 |
| --- | --- |
| 무결성·증거 선행 조건 실패 | `INSUFFICIENT_EVIDENCE`. Runtime 또는 자료 문제를 Plugin 결함으로 귀속하지 않는다. |
| 인증·할당량·네트워크·도구 및 준비 실패 | `RUNTIME_OR_EXTERNAL_TOOL`. 명령 실패로 원인까지 입증할 수 없으면 `SUSPECTED`. |
| Skill 발견·주입·출처 검증 실패 | `REFERENCE_OR_SKILL_STRUCTURE`의 `SUSPECTED`. 실제 누락 참조는 원본/스테이징/실패 출처를 따로 대조한다. |
| 루브릭 부재, 유효 표 불일치, Judge 관련 제한 | `TEST_OR_EVALUATION_CRITERIA`. |
| 결정론 규칙 위반 | `OUTPUT_OR_FUNCTION`. 원문이나 구성의 결함 여부는 별도 근거를 요구한다. |
| 인용 근거를 갖춘 의미 위반 | 응답 결함은 `OUTPUT_OR_FUNCTION`, 지침 관련 주장은 `PLUGIN_INSTRUCTIONS`. 인용만으로 원본 지침 결함을 확정하지 않으므로 `SUSPECTED`. |
| 근거로 원인이 결정되지 않음 | `INSUFFICIENT_EVIDENCE`, `UNKNOWN`. |

확실성·분류·자동수리 적격성은 각각 기록한다. 실제로 실행되지 않았거나 재생 값이 바뀐 경우 보존 증거를 연결하고 자동 후보 편집을 허용하지 않는다. 기존 분류 및 재생 Script가 기준본이다. [기존 실패 분석](../../runners/failure_analysis.py#L149)
