---
command_id: qa.target.register
command_revision: 1
inputs: ["target_config_ref","source_ref","source_metadata_ref"]
optional: ["release_id"]
outputs: ["registration_ref"]
skills: []
tools: ["read.bound","run.script","write.record"]
loads: []
---

# qa.target.register

등록한 Plugin 스냅샷과 Skill 인벤토리를 확인한다.

## 입력과 출력

필수 입력 `target_config_ref`, `source_ref`, `source_metadata_ref`.
선택 입력 `release_id`.
출력 `registration_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

대상 설정과 메타데이터는 승인된 읽기 루트에 있고 원본 매니페스트를 참조해야 한다.

## 완료 기준

설정·릴리스·파일 바이트를 대조한 인벤토리와 원본 매니페스트 해시를 `registration_ref`로 게시한다.

## 허용 도구

`read.bound`, `run.script`, `write.record`.

## 실패 처리

대상·릴리스 불일치나 손상 파일은 `TARGET_MISMATCH` 또는 `SOURCE_CHANGED`로 기록한다.
