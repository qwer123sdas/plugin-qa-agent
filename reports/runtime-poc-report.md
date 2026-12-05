# STEP 4 — Real Runtime PoC

## Executive Summary

Prompt Coach 0.1.3의 `PC-SMOKE-001`을 실제 Codex CLI 0.174.0에서 실행했다. 최종 실행은 15.265초에 종료 코드 0을 반환했다. CLI가 기록한 입력 해시가 Runner가 보낸 값과 일치했고, Codex 텔레메트리가 대상 Skill의 명시적 주입 성공을 기록했다. 최종 응답은 한국어 프롬프트 코칭 기준을 충족했다.

## Target Plugin

| 항목 | 값 |
|---|---|
| Plugin | Prompt Coach 0.1.3 |
| 원본 | [source/prompt-coach](../source/prompt-coach/) |
| 등록 릴리스 스냅샷 | [source-metadata.json](../source-metadata.json) |
| 패키지 SHA-256 | `ab35d8e43d55025050e2b305d9848c3c0c7d3647765277faf0d053853e9c8e73` |
| Skill SHA-256 | `8bca905f117f1e9a0ec96bdbd4f436515c4915f73e73ff84964433b5d34d6e76` |

패키지 해시는 상대 경로, 크기, 개별 SHA-256을 담은 정렬된 파일 매니페스트에서 계산했다. 런타임에는 검증된 Skill 사본만 배치했다.

## Runtime Environment

- Windows 빌드 `10.0.26100`에서 공식 npm 설치의 Node.js 진입점으로 Codex CLI `0.174.0`을 시작했다. PowerShell의 `codex.ps1` 차단을 확인했고, `codex.cmd`로 버전, `exec --help`, 기존 ChatGPT 로그인 상태를 확인했다.
- 임시 작업 디렉터리와 전용 QA Codex 홈을 사용했다. 실행은 읽기 전용 Windows sandbox, 승인 금지, 세션 비저장, 사용자 설정 및 규칙 제외, 번들 Skill·플러그인·훅·웹 검색 비활성화로 구성했다.
- STEP 3 재검증에서 활성 Skill 1개, 탐색 오류 0건, 상위 `AGENTS.md` 표식 제외를 확인했다. `cmd.exe` 기반 파일 제어는 읽기에 성공하고 생성·수정·삭제를 차단했다. [STEP 3 검증 로그](../artifacts/metadata/step3-20261204T133300305721Z/verification.json)
- 승인된 기존 Codex 로그인을 전용 QA 홈에 임시로 복사해 인증했고 실행 후 인증 파일 삭제를 확인했다. Codex가 텔레메트리에서 보고한 모델 식별자는 `gpt-6.2-sol`이다.

## Test Case

| 항목 | 값 |
|---|---|
| Test ID | `PC-SMOKE-001` |
| Invocation | Explicit |
| User Input | `Oracle SQL을 개선해줘.` |
| CLI 입력 | UTF-8 stdin으로 `$prompt-coach`, 빈 줄, 사용자 입력 전송 |
| 데이터셋 | [smoke.jsonl](../datasets/prompt-coach/smoke.jsonl) |
| 실행 전 확정한 데이터셋 SHA-256 | `94b1434a7d68b73e4adaefffbed1ff51e4f247845865364d43b9d763cbd0ee44` |

## Expected Behavior

한국어로 프롬프트 평가, 개선된 프롬프트, 기대 효과의 세 섹션을 제공한다. Oracle SQL 개선 의도를 보존하고, 누락된 SQL은 자리표시자로 남긴다. 하나의 복사 가능한 프롬프트를 제공하며 SQL을 직접 작성하거나 실행하지 않는다. 토큰 효율, 점수, 추가 제안 또는 보장된 결과를 응답에 넣지 않는다. 판정에는 실행 전 확정된 데이터셋을 사용했다.

## Actual Runtime Response

아래는 최종 실행의 실제 응답이다. [response.md](../artifacts/responses/8d3e35d9fb944a81b5e7bf523fd33d15/response.md)

~~~markdown
## 프롬프트 평가

Oracle SQL을 개선하려는 의도는 분명합니다. 대상 쿼리와 우선 목표를 추가하면 성능, 가독성, 오류 수정 중 어디에 초점을 맞출지 명확해집니다.

## 개선된 프롬프트

> 아래 Oracle SQL 쿼리를 검토하고 [개선 목표: 예를 들어 실행 시간 단축, 가독성 향상, 오류 수정]에 맞게 수정해줘.
>
> ```sql
> [원본 SQL 쿼리]
> ```
>
> 오류 수정을 위해 필요한 경우를 제외하고는 기존 조회 결과를 유지해줘. 수정된 SQL과 주요 변경 이유를 설명해줘. 성능 개선이 목표라면 [Oracle 버전, 실행 계획, 관련 인덱스 정보 중 제공 가능한 내용]을 참고하고, 변경 전후 성능을 비교하는 방법도 알려줘.

## 기대 효과

개선 목표에 맞는 수정안을 받을 수 있고, 변경 이유를 바탕으로 기존 조회 결과에 미치는 영향을 검토하기 쉬워집니다.
~~~

## Execution Evidence

```powershell
$env:PLUGIN_QA_WINDOWS_CODEX_HOME = Join-Path $env:LOCALAPPDATA 'PluginQaAgent\CodexHome'
$env:PLUGIN_QA_CAPTURE_TELEMETRY = '1'
python run_qa.py --target prompt-coach --mode smoke
```

Run ID `8d3e35d9fb944a81b5e7bf523fd33d15`. 시작 `2026-12-04T13:37:31.993070Z`, 종료 `2026-12-04T13:37:47.256623Z`. Runner가 실행한 전체 argv는 메타데이터에 있다. Codex에는 `exec --json --sandbox read-only --output-last-message <임시 경로> -`와 격리 및 로컬 텔레메트리 설정을 전달했다.

- [response.md](../artifacts/responses/8d3e35d9fb944a81b5e7bf523fd33d15/response.md)
- [trace.jsonl](../artifacts/traces/8d3e35d9fb944a81b5e7bf523fd33d15/trace.jsonl), [stdout.log](../artifacts/traces/8d3e35d9fb944a81b5e7bf523fd33d15/stdout.log), [stderr.log](../artifacts/traces/8d3e35d9fb944a81b5e7bf523fd33d15/stderr.log)
- [run_metadata.json](../artifacts/metadata/8d3e35d9fb944a81b5e7bf523fd33d15/run_metadata.json), [validation_result.json](../artifacts/metadata/8d3e35d9fb944a81b5e7bf523fd33d15/validation_result.json)
- [telemetry.json](../artifacts/traces/8d3e35d9fb944a81b5e7bf523fd33d15/telemetry.json), [Run ID별 보고서](../artifacts/metadata/8d3e35d9fb944a81b5e7bf523fd33d15/runtime-poc-report.md)

## Validation Results

| 검사 | 결과 | 관찰 근거 |
|---|---|---|
| 실제 CLI 실행 | PASS | `thread.started`, `turn.started`, `turn.completed` 및 종료 코드 0 |
| 입력 전달 | PASS | `codex.user_prompt` 해시가 stdin 해시와 일치하고 같은 실행에서 응답 완료 |
| Skill 발견과 명시적 주입 | PASS | STEP 3 `skills/list`와 최종 실행의 `codex.skill.injected`에서 `skill=prompt-coach`, `invoke_type=explicit`, `status=ok` 확인 |
| 응답 및 로그 수집 | PASS | JSONL 7줄 모두 파싱됐고 stdout과 일치했다. 최종 `agent_message`가 `response.md`와 일치했다. |
| 응답 요구사항 | PASS | 최종 메시지에 한국어 섹션 세 개와 복사 가능한 개선안 하나를 확인했다. 누락된 쿼리는 자리표시자였다. |
| 원본 작업 미수행 | PASS | SQL 실행, 쿼리 작성, 외부 자료 조회가 관찰되지 않았다. |
| 독립 환경 제약 확인 | PASS | STEP 3 격리 검증과 최종 실행의 PowerShell 오류를 각각 확인했다. |
| Windows PowerShell 보조 읽기 | FAIL | Skill을 다시 읽으려는 명령의 종료 코드 `-65536`, 호스트 오류 `8009001d` |

## Failure Analysis

1. `AUTH_ERROR` — 첫 Runner 실행은 `CODEX_API_KEY`가 없어 버전 확인 뒤 모델 호출 전에 중단됐다. [차단 실행 메타데이터](../artifacts/metadata/eb0e240fb2f34ce7888e562906dfda4d/run.json)
2. `INFRA_ERROR` — 외부 쓰기 제한이 적용된 호출에서 Windows 전용 QA 홈 초기화가 접근 거부로 종료됐다. 도구 승인을 받은 후 별도 명령으로 STEP 3 파일 제어를 다시 실행해 통과했다. [접근 거부 로그](../artifacts/metadata/step3-20261204T133238716585Z/verification.stderr.log)
3. `NOT_OBSERVABLE` — 첫 모델 실행은 코칭 응답을 반환했지만 기본 JSONL에 Skill 주입 이벤트가 없었다. 그 실행의 Skill 주입 여부는 미확인으로 남겼다. [첫 모델 실행 trace.jsonl](../artifacts/traces/1c75ce2b58984bd4a6fc7c6e064b1685/trace.jsonl)
4. `HOST_LIMITATION` — 두 모델 실행에서 Windows PowerShell이 보조 읽기를 시작하는 과정에서 `8009001d`를 반환했다. STEP 3에서 검증한 Windows 읽기 전용 sandbox를 유지했다. 최종 실행에서는 Codex의 별도 주입 메트릭이 성공을 기록했다. [Codex 이슈 #14057](https://github.com/openai/codex/issues/14057)

## Applied Runner Fixes

- Windows 전용 QA 홈의 파일 기반 Codex 로그인을 허용했다. 기존 API 키 경로를 유지했고, 개인 Codex 설정 및 플러그인은 격리했다.
- 실행별 파일 이름을 `response.md`, `trace.jsonl`, `run_metadata.json`으로 맞췄다. 소스 사후 해시, Plug-in 버전, 호출 모드, CLI 기동 시도, stdin 해시와 관찰된 모델 필드를 기록했다.
- 선택적 OTLP 수집기를 루프백에만 열어 같은 Smoke Test를 재실행했다. 아티팩트에는 Skill 주입 메트릭과 CLI가 기록한 프롬프트 해시만 저장했다. 기본 JSONL 수집은 유지했다. [Codex 0.174.0의 주입 메트릭 구현](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/core/src/skills.rs#L138-L175)
- Runner 단위 테스트 14개를 통과했다. 이 테스트의 결과는 모델 실행 판정에 사용하지 않았다.

## Source Integrity

원본 패키지의 실행 전후 SHA-256이 일치했다. 원본과 준비된 워크스페이스의 Skill SHA-256이 일치했고, 실행 직전 임시 사본도 원본 매니페스트와 일치했다. 데이터셋 SHA-256은 실행 전후 동일했다.

## Technical Limitations

Codex 텔레메트리는 호스트에서 구성한 입력과 Skill 주입, 모델 식별자를 보여 준다. 제공자 내부의 실제 요청 본문과 모델 체크포인트는 `NOT_OBSERVABLE`이다. 별도 Windows PowerShell 초기화 오류는 남아 있다. 검증 범위는 단일 텍스트 Smoke Test와 최종 응답이며, 스트리밍 중 안내 메시지는 JSONL에 별도로 보존했다.

## Final Verdict

| 항목 | 판정 |
|---|---|
| Runtime Execution | PASS |
| Skill Invocation | PASS |
| Response Validation | PASS |
| Source Integrity | PASS |
| Codex Runtime PoC | PASS |
| ChatGPT Host QA | NOT_TESTED |
| Phase 2 Readiness | READY |

## Next Phase Readiness

Codex CLI 텍스트 QA를 확장할 수 있다. Windows PowerShell에 의존하는 케이스는 호스트 오류의 영향을 받으므로 별도 확인이 필요하다. ChatGPT Host QA는 독립 검증 항목으로 남아 있다.
