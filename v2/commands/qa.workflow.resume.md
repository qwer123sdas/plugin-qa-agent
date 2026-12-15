---
command_id: qa.workflow.resume
command_revision: 1
inputs: ["workflow_id","checkpoint_ref"]
optional: []
outputs: ["checkpoint_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: []
---

# qa.workflow.resume

기존 Pipeline 또는 일정 회차를 안전한 체크포인트에서 재개한다.

## 입력과 출력

필수 입력 `workflow_id`, `checkpoint_ref`.
출력 `checkpoint_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

최신 체크포인트의 해시와 승인, 장부·잠금·시작/영수증·자식 종료를 대조한다.

## 완료 기준

기존 완료 기록은 재사용하고 이번에 진행 또는 보류된 작업을 `checkpoint_ref`에 남긴다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.
하위 Task는 각 명세와 상위 승인에 공통으로 허용된 능력만 사용한다.

## 실패 처리

바인딩·잠금·미확정·재시도 승인 문제를 차단 이유로 기록한다. 재개로 카운터를 초기화하지 않는다.
