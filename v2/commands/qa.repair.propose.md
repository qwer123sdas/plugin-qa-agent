---
command_id: qa.repair.propose
command_revision: 1
inputs: ["plan_ref","analysis_ref","parent_manifest_ref","repair_scope_ref","proposal_profile_ref"]
optional: ["manager_context_ref"]
outputs: ["proposal_ref"]
skills: ["qa-repair-proposal"]
tools: ["read.bound","run.script","infer.repair","write.record"]
loads: []
---

# qa.repair.propose

확정된 결함의 허용 범위에서 최소 제안을 만든다.

## 입력과 출력

필수 입력 `plan_ref`, `analysis_ref`, `parent_manifest_ref`, `repair_scope_ref`, `proposal_profile_ref`.
선택 입력 `manager_context_ref`.
출력 `proposal_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

승인된 수정 범위와 부모 매니페스트, 분석 근거를 확인한다. 호스트 위임 시 `manager_context_ref`의 제한된 참조 제안 입력을 제공한다.

## 완료 기준

승인 범위와 검증된 구조화 응답 또는 검토 필요 결정을 `proposal_ref`로 기록한다.

## 허용 도구

`read.bound`, `run.script`, `infer.repair`, `write.record`.

## 실패 처리

적격 변경 없음과 `REPAIR_NEEDS_REVIEW`를 보존한다. `PROPOSAL_INVALID` 또는 처리 미확정에서는 후보를 적용하지 않는다.
