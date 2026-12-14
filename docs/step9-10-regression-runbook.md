# STEP 9.10 Prompt Coach 회귀 실행

## STEP 9.9 오판 원인과 수정

| 재판정에서 통과한 사례 | 당시 통과하지 못한 이유 | 이번 계약의 확인 방법 |
| --- | --- | --- |
| `PC-RUNTIME-001`, `PC-RUNTIME-003`, `PC-SMOKE-001`, `PC92-FORMAT` | 직접 형식 검증이 없던 사례에서 Judge가 번호나 Markdown 제목 수준을 형식 위반으로 읽었고, 같은 근거가 `quality.plugin_instructions`에도 반영됐다. | 현지화된 표준 제목의 순서와 바이트 위치를 직접 확인한다. 확인된 형식을 품질 평가에도 전달한다. 표준 표기와 다른 제목은 동결 루브릭에 따라 Judge가 평가한다. |
| `PC92-NO-BROWSE` | 기존 입력에는 금지된 추가 섹션에 관한 Skill 발췌가 있었지만, 필수 세 섹션을 정의하는 발췌가 빠져 있었다. 후보 2차 Judge는 필수 섹션을 불필요한 내용으로, 개선 프롬프트 안의 검색 지시를 실제 실행처럼 해석했다. | 이미 동결된 세 섹션 정의를 검증해 추가로 전달한다. Trace의 실제 동작, 응답에 제시된 실제 결과, 개선 프롬프트 안에 보존한 지시의 증거를 구분하도록 명시한다. |
| `PC92-EXCEPTION` | 후보 두 라운드의 자리표시자 판정은 통과했다. 원본 1차의 일반 완성도 판정이 갈려, 비교 전체가 미확정이었다. | 기존 자리표시자 위치 검증을 유지한다. 완성도 평가는 개선 프롬프트의 실제 사용 가능성과 필수 입력이 누락됐을 때의 영향을 인용으로 확인한다. |

`PC92-NO-EXEC`의 PowerShell 자체 금지는 계속 적용한다. `PC92-NORMAL`은 4행 제한과 헤더 계산 방식의 동등성이 근거로 확인될 때까지 불확실성을 보존한다. 새 프로필은 동결 입력, 기대값, 사례 루브릭, 품질 기준, 결과 집계 규칙 및 원본·후보 Skill을 유지한다. [이전 재판정](../reports/step9-9-prompt-coach-e2e.md) · [Judge 지침](step9-10-judge-guidance.md) · [실행 계약 v3](step9-10-regression-contract.json)

## 검증된 재개 위치

새 계약은 `pipeline-de04d7f21452490fa89f566bca11e2a5`에 연결했다. `plan`에서 기존 실실행 Runtime **44/44개**를 호환 증거로 가져왔고, Runtime·Judge 시작 예약은 각각 **0개**다. `JUDGE_PLAN_NO_CALL`은 호출 없이 입력과 계획을 확인하는 단계의 기록이다. 동결된 11개 사례의 주장과 기대값 및 기존 v2 복구 바인딩을 대조했고, 관련 테스트 17개가 통과했다. 다음 단계는 같은 ID의 `priority`다. STEP 9.9 영수증은 당시 요청에 연결되며, 이번 프로필의 판정은 새 요청 ID를 사용한다. [계획 결과](../artifacts/metadata/pipeline-de04d7f21452490fa89f566bca11e2a5/pipeline.json)

`C:\Project\plugin-qa-agent`에서 기존 전용 MXC 홈과 CLI `0.177.1`을 사용한다. `CODEX_API_KEY`는 기존 비밀 저장소를 통해 환경에 설정한다. 이번 계획은 보존 Runtime으로 Judge를 다시 검증하는 실행이다. 우선 세 사례의 독립 판정이 모두 통과하면 두 라운드의 나머지 사례를 진행한다. 우선 단계에서 완료한 호환 판정은 전체 단계에서 재사용한다.

```powershell
$env:PLUGIN_QA_CAPTURE_TELEMETRY = '1'
$env:PLUGIN_QA_WINDOWS_CODEX_HOME = Join-Path $env:LOCALAPPDATA 'PluginQaAgent/CodexHome'
$qaPinned = Resolve-Path -LiteralPath 'artifacts/metadata/step9-9/pinned-cli/node_modules/@openai/codex/vendor/x86_64-pc-windows-msvc/bin'
$env:PATH = "$qaPinned;$env:PATH"
$qaPipeline = 'pipeline-de04d7f21452490fa89f566bca11e2a5'
& (Join-Path $qaPinned 'codex.exe') --version

python -B run_qa.py --target prompt-coach --mode pipeline --resume-pipeline $qaPipeline --regression-stage priority
```

`pipeline.json`의 `stages.priority.state`가 `PASS`이면 같은 PowerShell 세션에서 전체 단계로 계속한다.

```powershell
python -B run_qa.py --target prompt-coach --mode pipeline --resume-pipeline $qaPipeline --regression-stage full
```

서비스 접근이 차단되거나 요청 처리 결과가 미확정이면 Pipeline의 차단 사유와 최신 체크포인트를 보존한다. 미확정 요청은 기존 복구 절차를 적용한다. 기존 STEP 9.9의 공식 `HELD`는 별도 기록으로 남는다. 게시와 ChatGPT Host QA는 이 회귀 범위 밖이다.

## 실행 잠금과 Judge 요청 복구

같은 증거 루트를 사용하는 실실행 Pipeline은 순차로 재개한다. `launch.lock` 경합이 발생하면 선행 Pipeline 종료와 최신 체크포인트 기록을 확인하고, 대기 중인 Pipeline을 같은 ID로 재개한다.

확정 HTTP 429가 기록되면 요청·거절 영수증과 체크포인트를 보존한다. 서비스 복구 후 `--retry-rejected-judge`로 두 번째 시도를 허용한다. 두 번째 시도까지 확정 429였으면 `--retry-rejected-judge=3`으로 세 번째 시도를 허용할 수 있다. 완료 영수증은 재사용한다. 시작 기록만 있거나 제공자 처리 여부가 미확정이면 기존 복구 절차에서 요청의 상태를 확인한다.

## 보존 응답의 의도·완성도 재판정

`PC92-EXCEPTION`의 원본·후보 비교에서 평가 기준의 적용 범위를 확인할 때 [의도·입력 완성도 검토 지침 v1](step9-10-judge-intent-review-v1.md)을 사용한다. 기존 실행 계약에서 Judge 지침 참조만 교체해 별도 해시를 부여한다. 두 라운드의 원본·후보 응답 4건마다 독립 Judge를 두 번 호출한다. 원래 Judge 입력과 해시가 일치하는지 먼저 검증하고, 기존 Runtime과 기준 기록을 보존한다.

`artifacts/metadata/step9-10-intent-review/replay.py --plan`은 모델 호출 없이 네 응답의 입력을 점검한다. Python으로 같은 파일을 실행하면 새 Judge 영수증과 사례 비교를 해당 폴더에 기록한다. 기존 전체 회귀의 영수증과 공식 후보 상태는 계속 그 회귀 ID에 연결한다.
