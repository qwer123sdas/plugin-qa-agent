---
command_id: qa.regression.verify
command_revision: 1
inputs: ["phase","plan_ref","execution_contract_ref","baseline_ref","candidate_ref"]
optional: ["priority_cases","archive_ref","priority_gate_ref"]
outputs: ["regression_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: ["../references/regression.md"]
---

# qa.regression.verify

동결된 조건에서 원본·후보의 회귀를 비교한다.

## 입력과 출력

필수 입력 `phase`, `plan_ref`, `execution_contract_ref`, `baseline_ref`, `candidate_ref`.
선택 입력 `priority_cases`, `archive_ref`, `priority_gate_ref`.
출력 `regression_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

후보 해시·실행 계약·우선 사례를 대조한다. 필요한 우선 게이트가 없으면 전체 실행을 시작하지 않는다.

## 완료 기준

`plan`은 새 시작 0건, `runtime-probe`는 우선 사례 실행 증거, `priority`는 우선 게이트, `full`은 양측 2라운드·응답당 2표의 결과를 `regression_ref`로 남긴다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.
하위 Task는 각 명세와 상위 승인에 공통으로 허용된 능력만 사용한다.

## 실패 처리

`PRIORITY_NOT_VERIFIED`, `REGRESSION_SLOTS_PENDING`, `REGRESSION_NOT_VERIFIED`의 사유를 근거와 함께 보존한다.

이 작업에서만 [판정 참조](../references/regression.md)를 읽는다.
