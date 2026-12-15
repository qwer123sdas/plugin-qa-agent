---
command_id: qa.outcome.combine
command_revision: 1
inputs: ["plan_ref","batch_ref","rule_refs","judgment_refs"]
optional: ["judge_unavailable_ref"]
outputs: ["evaluation_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: ["../references/failure-classification.md"]
---

# qa.outcome.combine

검증된 규칙과 의미 판정을 통합한다.

## 입력과 출력

필수 입력 `plan_ref`, `batch_ref`, `rule_refs`, `judgment_refs`.
선택 입력 `judge_unavailable_ref`.
출력 `evaluation_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

모든 평가의 계획·배치·시도 및 근거를 서로 대조한다. Judge 결과가 없으면 평가 불가 사유를 연결한다.

## 완료 기준

Runtime 게이트와 결정 코드, 사례·배치 판정 및 충돌을 `evaluation_ref`에 게시한다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.

## 실패 처리

`EVALUATION_INPUT_MISMATCH`를 차단하고 평가 불가를 합격으로 계산하지 않는다.

이 작업에서만 [판정 참조](../references/failure-classification.md)를 읽는다.
