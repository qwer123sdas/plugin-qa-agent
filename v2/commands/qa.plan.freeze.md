---
command_id: qa.plan.freeze
command_revision: 1
inputs: ["registration_ref","approved_spec_ref","dataset_ref","runtime_profile_ref"]
optional: []
outputs: ["plan_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: []
---

# qa.plan.freeze

승인 명세를 실행 계획으로 고정한다.

## 입력과 출력

필수 입력 `registration_ref`, `approved_spec_ref`, `dataset_ref`, `runtime_profile_ref`.
출력 `plan_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

독립 승인, 등록·데이터셋·출처 및 Runtime 설정의 해시를 대조한다.

## 완료 기준

원시 해시와 독립 승인에 연결할 계획 ID를 `plan_ref`로 게시한다. 기존 계획은 덮어쓰지 않는다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.

## 실패 처리

승인 누락은 `APPROVAL_REQUIRED`, 변경된 기대값·데이터셋은 `EXPECTATIONS_CHANGED` 또는 `DATASET_CHANGED`로 차단한다.
