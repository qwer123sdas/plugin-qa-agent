---
command_id: qa.evidence.import
command_revision: 1
inputs: ["kind","archive_ref","plan_ref","execution_contract_ref","slot","expected_identity_ref"]
optional: []
outputs: ["import_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: []
---

# qa.evidence.import

보존 Runtime 또는 Judge 증거의 슬롯 호환성을 검증한다.

## 입력과 출력

필수 입력 `kind`, `archive_ref`, `plan_ref`, `execution_contract_ref`, `slot`, `expected_identity_ref`.
출력 `import_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

아카이브를 승인된 읽기 루트로 고정하고 `kind`, 계획·프로필·슬롯을 대조한다.

## 완료 기준

호환 완료만 `REUSED`로 기록하고 미확정·불호환 및 이전 출처를 `import_ref`에 보존한다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.

## 실패 처리

`PROFILE_MISMATCH`, `EVIDENCE_CHANGED`, `ARCHIVED_JUDGE_OUTCOME_UNCONFIRMED`를 구별한다.
