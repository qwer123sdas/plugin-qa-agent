---
command_id: qa.evidence.rules
command_revision: 1
inputs: ["test_id","run_id","evidence_index_ref"]
optional: ["dataset_ref","plan_ref","review_ref"]
outputs: ["rules_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: []
---

# qa.evidence.rules

보존 응답과 Trace에서 결정론 규칙을 재생한다.

## 입력과 출력

필수 입력 `test_id`, `run_id`, `evidence_index_ref`.
선택 입력 `dataset_ref`, `plan_ref`, `review_ref`.
출력 `rules_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

`dataset_ref` 또는 `plan_ref` 중 하나를 사용한다. 증거 인덱스와 사례·시도 식별자를 대조한다.
불일치 검토에서는 현재 Workflow에 게시된 `review_ref`와 같은 응답·프로필의 유효 표를 사용한다.

## 완료 기준

규칙별 판정과 결측 사유를 포함한 `rules_ref`를 게시한다. 신규 대상 실행과 모델 호출은 0건이다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.

## 실패 처리

시도 바인딩이나 해시가 다르면 `ATTEMPT_BINDING_MISMATCH` 또는 `EVIDENCE_CHANGED`를 남긴다.
