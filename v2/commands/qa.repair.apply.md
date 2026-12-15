---
command_id: qa.repair.apply
command_revision: 1
inputs: ["proposal_ref","analysis_ref","plan_ref","parent_manifest_ref","repair_scope_ref"]
optional: []
outputs: ["candidate_ref"]
skills: []
tools: ["read.bound","run.script","write.candidate","write.record"]
loads: ["../references/candidate-policy.md"]
---

# qa.repair.apply

검증된 제안을 격리 후보에 적용한다.

## 입력과 출력

필수 입력 `proposal_ref`, `analysis_ref`, `plan_ref`, `parent_manifest_ref`, `repair_scope_ref`.
출력 `candidate_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

부모 해시, 분석 근거와 수정 권한을 재검증한다. 경로는 승인된 누락 참조의 추가만 허용한다.

## 완료 기준

원본 재검증 후 후보 매니페스트·diff와 `qa_status=NOT_RUN`을 `candidate_ref`에 게시한다.

## 허용 도구

`read.bound`, `run.script`, `write.candidate`, `write.record`.

## 실패 처리

`UNSAFE_PATH`, `PARENT_CHANGED`, `CANDIDATE_MANIFEST_MISMATCH` 시 적용을 차단하고 실패 증거를 보존한다.

이 작업에서만 [판정 참조](../references/candidate-policy.md)를 읽는다.
