# Codex Host Adapter

운영자가 승인한 Codex 세션을 V2의 첫 QA Manager 호스트로 연결한다. [Adapter](codex.py)는 `qa.plan.draft`, `qa.judge.evaluate`, `qa.repair.propose`에 대해 `prepare()`로 선택 문서와 승인 자료를 담은 `CodexHandoff`를 만든다. `collect()`는 작업자가 실제 제공한 JSONL·stderr·종료 코드를 보존하고, 관측된 도구 호출이 없고 한 턴이 완료된 JSON 제안만 제출 메일박스에 넣는다. 전달 결과의 `SUBMITTED`는 Task 완료와 별개다.

`argv`는 Codex CLI의 `exec --json --ephemeral --sandbox read-only -` 인수 배열이며 `stdin`은 고정 지시·선택한 문서와 비신뢰 사례 데이터의 UTF-8 바이트다. 셸 문자열을 조립하지 않는다. 사용 중인 CLI 버전에서 옵션과 격리를 먼저 검증해야 한다. `qa.*` ID는 애플리케이션 Command ID다. Codex의 Skill 발견 또는 CLI 실행은 이를 네이티브 슬래시 명령으로 등록하지 않는다. [Codex 비대화형 실행](https://learn.chatgpt.com/docs/non-interactive-mode) · [Codex Skill](https://learn.chatgpt.com/docs/build-skills)

### 관리자 자료

제어기가 `manager_context_ref`를 Task에 승인 바인딩한다. JSON 레코드는 `schema_version: 1`, `command_id`, `payload`를 포함한다. 초안은 V1 생성 요청 형태, Judge는 V1 사례·품질 기준과 `untrusted_data`, 제안은 V1의 결함과 `untrusted_data` 형태를 사용한다. Judge의 `judge_profile_ref`는 `variant` (`base`, `evidence_review`, `verified_sections`), `polarity`, `instruction_sha256`와 선택 `guidance_ref`를 가진다. 바이트가 일치하는 V1 지침을 가져오되, Codex 전송 봉투와 전체 프롬프트 해시는 이전 HTTP 요청과 별개로 기록한다.

승인된 격리 작업자에서만 handoff를 실행하며 작업 디렉터리와 홈, 사용 가능한 도구 및 Manager 저장소 권한을 외부 브로커가 검증한다. `read-only` 설정만으로 파일 읽기나 도구 미사용을 보장할 수 없다. Adapter는 프로세스를 시작하지 않으며, 수집된 JSONL에서 관측된 행동은 제출 전에 차단한다. 운영 브로커가 예약·자식 수명 주기·권한을 각각 책임진다.

<a id="target-projection"></a>

### Judge 실행과 영수증

[Judge 브로커](codex_judge.py)는 독립된 읽기 전용 Codex 세션에 사례별 `--output-schema`를 적용한다. 스키마는 허용된 의미 평가 ID를 JSON 키로 요구한다. 결정론적 검사 결과는 증적으로 제공하며 판정 키에는 포함하지 않는다. Adapter는 응답을 공통 판정 배열로 변환한다.

브로커는 실행 예약에 프롬프트 SHA-256을 고정하고, 실행 후 로컬 텔레메트리의 관측 해시와 JSONL 세션 ID를 대조한다. 일치한 영수증만 처리 완료로 등록할 수 있다. Worker의 파일 출력과 JSONL 최종 메시지도 일치해야 제출할 수 있다. 재개 시 같은 증적을 다시 검증한다.

### 대상 Runtime 투영

대상 Runtime은 Manager 어댑터의 지원 역할이 아니다. 승인된 별도 대상 실행기가 `target_prompt()`에 확인된 `skill_id`와 사례를 넘기면 `$skill_id`, 빈 줄, `input` 원문만 출력한다. [공통 입력 경계](../references/runtime-boundary.md)에 따라 Manager 문서나 계획/기대값/Judge 기준의 참조까지 대상 작업 공간에서 읽을 수 없게 구성한다. 이 단계에서 실제 실행기 연결이나 운영 ACL 설정을 수행하지 않았다.
