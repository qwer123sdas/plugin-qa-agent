---
command_id: qa.judge.evaluate
command_revision: 1
inputs: ["plan_ref","execution_contract_ref","test_id","run_id","slot","response_ref","judge_profile_ref"]
optional: ["previous_evaluation_ref","observation_refs","manager_context_ref"]
outputs: ["judgment_ref"]
skills: ["qa-independent-judge"]
tools: ["read.bound","run.script","infer.judge","write.record"]
loads: []
---

# qa.judge.evaluate

하나의 응답 슬롯에 대해 독립 판정 한 표를 생성한다.

## 입력과 출력

필수 입력 `plan_ref`, `execution_contract_ref`, `test_id`, `run_id`, `slot`, `response_ref`, `judge_profile_ref`.
선택 입력 `previous_evaluation_ref`, `observation_refs`, `manager_context_ref`.
출력 `judgment_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

`verified_sections` 프로필은 승인된 `execution_contract_ref` 안에 `section_contract_ref`를 요구한다. 검사 대상은 동결된 사례의 루브릭 해시와 응답 구조 기준에 일치해야 한다. 섹션 검사 결과는 판정 합산에 결정론적 결과로 포함한다.

검증된 Runtime 응답, 승인 루브릭·프로필 및 투표 슬롯을 바인딩한다. 호스트 위임 시 `manager_context_ref`의 해당 슬롯 자료만 제공한다.

## 완료 기준

실행 및 영수증, 스키마·인용 검증을 포함한 `judgment_ref`를 게시한다. 유효한 FAIL이나 불확실성도 보존한다.

## 허용 도구

`read.bound`, `run.script`, `infer.judge`, `write.record`.

## 실패 처리

잘못된 출력 또는 출처는 `JUDGE_OUTPUT_INVALID`, 처리 미확정은 `REQUEST_OUTCOME_UNCONFIRMED`로 기록한다. 유효한 표는 재시도하지 않는다.
