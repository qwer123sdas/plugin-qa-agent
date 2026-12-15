---
command_id: qa.plan.draft
command_revision: 1
inputs: ["registration_ref","skill_id","excerpts","regression_refs"]
optional: ["proposal_ref","manager_context_ref"]
outputs: ["draft_ref"]
skills: ["qa-plan-authoring"]
tools: ["read.bound","infer.author","run.script","write.record"]
loads: []
---

# qa.plan.draft

요구사항과 사례 초안을 만든다.

## 입력과 출력

필수 입력 `registration_ref`, `skill_id`, `excerpts`, `regression_refs`.
선택 입력 `proposal_ref`, `manager_context_ref`.
출력 `draft_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

등록된 Skill과 출처 발췌, 동결된 회귀 식별자를 확인한다. 호스트 위임 시 승인된 `manager_context_ref`를 사용한다.

## 완료 기준

출처와 커버리지, 미해결 항목을 검사한 `draft_ref`를 보존한다. 초안 상태에서 Runtime을 시작하지 않는다.

## 허용 도구

`read.bound`, `infer.author`, `run.script`, `write.record`.

## 실패 처리

출처·중복·범위 위반은 `BROKEN_SOURCE` 또는 `REGRESSION_CONFLICT`, 출력을 검증할 수 없으면 `PROPOSAL_INVALID`로 기록한다.
