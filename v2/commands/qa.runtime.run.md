---
command_id: qa.runtime.run
command_revision: 1
inputs: ["plan_ref","plan_id","cases","runtime_profile_ref"]
optional: ["candidate_ref"]
outputs: ["batch_ref"]
skills: []
tools: ["read.bound","run.script","run.target","write.record"]
loads: ["../references/runtime-boundary.md"]
---

# qa.runtime.run

고정된 사례를 실제 대상 Runtime에서 실행하고 배치 증거를 남긴다.

## 입력과 출력

필수 입력 `plan_ref`, `plan_id`, `cases`, `runtime_profile_ref`.
선택 입력 `candidate_ref`.
출력 `batch_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

계획 ID·프로필·원본 또는 후보 해시를 대조하고 격리·예산·예약을 확인한다. 대상 입력은 [Runtime 입력 경계](../references/runtime-boundary.md)를 따른다.

## 완료 기준

요청 사례마다 실제 시도 또는 미실행 근거와 Trace·종료·무결성 참조를 `batch_ref`에 연결한다.

## 허용 도구

`read.bound`, `run.script`, `run.target`, `write.record`.

## 실패 처리

사전 점검 차단과 실행 미확정을 구분한다. `REQUEST_OUTCOME_UNCONFIRMED`가 남은 슬롯은 다시 발송하지 않는다.
