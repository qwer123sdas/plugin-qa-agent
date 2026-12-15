---
command_id: qa.workflow.run
command_revision: 1
inputs: ["mode"]
optional: ["plan_ref","batch_ref","draft_ref","approved_spec_ref"]
outputs: ["workflow_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: []
---

# qa.workflow.run

승인된 Workflow를 새 캠페인 또는 기존 캠페인 범위에서 실행한다.

## 입력과 출력

필수 입력 `mode`.
선택 입력 `plan_ref`, `batch_ref`, `draft_ref`, `approved_spec_ref`.
출력 `workflow_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

`full`, `evaluate_only`, `auto_repair`의 모드 제약을 적용한다. 평가 전용은 바인딩된 배치가 필요하며 실행은 승인 계획이 필요하다.

## 완료 기준

하위 Task·증거·결정 및 체크포인트를 `workflow_ref`에 연결한다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.
하위 Task는 각 명세와 상위 승인에 공통으로 허용된 능력만 사용한다.

## 실패 처리

`APPROVAL_REQUIRED`, `BUDGET_EXHAUSTED`, `DEPENDENCY_BLOCKED`를 구분하며 권한 없는 하위 작업을 발송하지 않는다.
