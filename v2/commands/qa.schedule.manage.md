---
command_id: qa.schedule.manage
command_revision: 1
inputs: ["action","schedule_id"]
optional: ["plan_ref","starts_at","every_seconds","slot"]
outputs: ["schedule_ref"]
skills: []
tools: ["read.bound","run.script","write.record","manage.schedule"]
loads: []
---

# qa.schedule.manage

로컬 일정과 회차를 제어한다.

## 입력과 출력

필수 입력 `action`, `schedule_id`.
선택 입력 `plan_ref`, `starts_at`, `every_seconds`, `slot`.
출력 `schedule_ref`. 필드 타입과 조건부 인자는 [Command Registry](../registry/commands.yaml)를 따른다.

## 선행 조건

`register`는 계획·시간대 포함 시각·간격, `run`은 정해진 슬롯이 필요하다. `start/stop`은 기존 일정 권한을 사용한다.

## 완료 기준

등록·작업자 시작·회차 실행·중지 표식 중 승인한 행동의 결과를 `schedule_ref`에 기록한다.

## 허용 도구

`read.bound`, `run.script`, `write.record`, `manage.schedule`.
하위 Task는 각 명세와 상위 승인에 공통으로 허용된 능력만 사용한다.

## 실패 처리

일정·잠금·무인 Judge 미가용을 구분한다. 중지 표식과 작업자 종료는 별개 증거로 보존한다.
