---
command_id: qa.failure.analyze
command_revision: 1
inputs: ["plan_ref","evaluation_ref"]
optional: []
outputs: ["analysis_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: ["../references/failure-classification.md"]
---

# qa.failure.analyze

실패 결과에서 원인과 수리 적격성을 귀속한다.

## 입력과 출력

필수 입력 `plan_ref`, `evaluation_ref`.
출력 `analysis_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

승인 계획·보존 평가 일치, 규칙 재생 및 인용·출처의 무결성을 확인한다.

## 완료 기준

분류·확실성·근거와 수리 적격성을 `analysis_ref`에 게시한다. 적격 0건도 유효하다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.

## 실패 처리

`EVIDENCE_CHANGED` 또는 `ANALYSIS_MISMATCH`로 귀속을 차단하고 근거 부족을 별도로 표시한다.

이 작업에서만 [판정 참조](../references/failure-classification.md)를 읽는다.
