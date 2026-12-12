# Plugin QA Agent 0.1.0 Release 검증

2026-12-11 · 검증 판정 **NO-GO** · 대상 버전 **0.1.0**

고정 Codex CLI `0.174.0`에서 실제 Runtime 모델 호출 5건이 성공했다. 다섯 시도에서 명시적 Skill 주입과 응답·trace 일치를 확인했다. 기본 배치의 PowerShell 필수 케이스는 `BLOCKED`였고 새 모델 호출은 없었다. 운영 Release는 보류한다. 독립 LLM 평가의 실모델 검증, 자동 수정·회귀 실행, 단절 배치의 지속 재개, 강제 토큰·비용 상한이 완료 기준에 미달한다.

버전은 `pyproject.toml`의 `0.1.0`을 사용했다. 별도 버전 정책 문서와 Release 태그는 발견되지 않았다. 검증 대상은 `f011ec0`을 기반으로 한 현재 작업 트리이며 기존 STEP 7 변경을 포함한다. 로컬 wheel을 검증용으로 빌드했다. [버전 설정](../pyproject.toml) · [코드·입력 매니페스트](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/verification-inputs.json)

## 실제 실행과 테스트

| 유형 | 검증 | 관측 결과 |
| --- | --- | --- |
| 실제 런타임 · 기본 설치 | Prompt Coach STEP 5 전체 배치 | `BLOCKED` 3건, 모델 시작 0건. 시스템 CLI `0.175.0`과 Release 고정 `0.174.0` 불일치. [배치](../artifacts/metadata/batch-7b7ecc2932f4422d8c60c07a32fdb039/batch.json) |
| 실제 런타임 · 고정 CLI | 기본 Prompt Coach STEP 5 전체 배치 | `PC-RUNTIME-001`, `PC-RUNTIME-003` `PASS`. `PC-RUNTIME-002` `BLOCKED`, PowerShell 초기화 `0x8009001D`. 종료 1. [배치](../artifacts/metadata/batch-ace61aec0078473e95471459a553f07e/batch.json) · [사전 점검](../artifacts/metadata/batch-ace61aec0078473e95471459a553f07e/preflight.json) |
| 실제 런타임 · 고정 CLI | 복사한 승인 명세와 기존 기대값으로 동결한 Prompt Coach 정상·경계 케이스 | `PASS` 2건, 종료 0. [배치](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/candidate-0.174.0-prompt-coach/artifacts/metadata/batch-e518f2904c7a411e8babc64ea721c8b0/batch.json) |
| 실제 런타임 · 고정 CLI | 별도 대상에 구성한 Formatter Skill | `PASS` 1건, 종료 0. 동일 엔진으로 별도 Skill 등록·실행을 확인했다. 검증 전용 구성 사용. [배치](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/candidate-0.174.0-inventory-fixture/artifacts/metadata/batch-88b214f21e07459599d9e02733520abb/batch.json) |
| 실제 OS 격리 · 고정 CLI | STEP 3 전용 QA 홈 검증 | `PASS`. 스테이징된 Skill 한 개 탐색, 파일 읽기 성공, 생성·수정·삭제 차단, 상위 지침 격리를 확인했다. 모델 호출 0건. [결과](../artifacts/metadata/step3-20261211T014800617569Z/verification.json) |
| 보존 실증거 재생 | STEP 4 및 STEP 6.7의 Prompt Coach·Formatter | STEP 4 주입과 응답은 `PASS`, 판정은 `INCONCLUSIVE`. `0.175.0`에서 수집된 정상·경계 증거는 두 대상 모두 결정적 재생 `PASS` 4건. 이 재생의 신규 모델 호출은 0건. [재검증 로그](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/historical-real.stdout.log) |
| 단위·통합 | 전체 `unittest` | 99개 통과, 종료 0. 순수 단위, 로컬 fixture 자식 프로세스, 모의 HTTP, 보존 실증거 재생 테스트를 포함한다. [로그](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/unittest.stderr.log) |
| 혼합 검증 | 최신 실증거로 결정적·의미·통합 CLI 재생 | `rules` 실증거 2건 `PASS`. `evaluate`와 `unified`는 기권 fixture로 검증했다. 통합 결과 2건 `INCONCLUSIVE`, 재평가에서도 동일 집계와 새 평가 ID 확인. 독립 모델 호출 0건. [CLI 기록](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/cli-live-evidence-replay.stdout.log) |
| 로컬 오프라인 · 일부 fixture | 정적 등록과 QA 초안 | Prompt Coach와 두 Skill을 포함한 인벤토리 등록 각각 종료 0. 별도 Formatter 초안은 fixture 어댑터로 종료 0. [Prompt Coach 등록](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/register-prompt-coach.stdout.log) · [두 번째 대상 등록](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/register-other.stdout.log) · [초안](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/draft-other.stdout.log) |
| 실제 독립 LLM | 별도 `judge_live.py` | `BLOCKED` 검증 환경에 `CODEX_API_KEY`가 없어 테스트 1건 건너뜀. 실모델 정확성과 응답의 평가기 제어 시도에 대한 판정은 `NOT_OBSERVABLE`. [로그](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/live-judge.stderr.log) |
| 실제 OS 제어 | 별도 프로세스의 실행 잠금 경쟁 | 같은 아티팩트 루트에서 동시 획득 거부, 다른 루트에서 획득 성공, 잠금 해제 후 획득 성공. [로그](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/os-launch-lock.stdout.log) |
| 로컬 패키징 | 의존성 및 검증용 wheel | `pip check` 통과. 설치된 빌드 도구로 `plugin_qa_agent-0.1.0-py3-none-any.whl` 빌드. wheel에 설정·대상·데이터셋은 포함되지 않아 운영에는 체크아웃이 필요하다. [의존성](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/pip-check.stdout.log) · [빌드](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/wheel-retry.stdout.log) |

새 실제 모델 호출 5건에서 입력 99,108 토큰, 캐시 입력 36,963 토큰, 출력 978 토큰이 관측됐다. 캐시 입력은 입력 합계에 포함된다. 비용은 `NOT_OBSERVABLE`이다. `PC-RUNTIME-002`의 주입·응답·토큰도 `NOT_OBSERVABLE`로 남겼다. 이전에 분리된 호스트 프로파일에서 같은 케이스가 통과한 기록은 해당 프로파일의 실증거로 유지했다. [최신 실증거 집계](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/fresh-real-evidence.stdout.log) · [보존된 PowerShell 성공 증거](../artifacts/metadata/step6-7-pc-runtime-002-mxc/approved-model-run/offline-verification.json)

## 아키텍처와 기능

```mermaid
flowchart LR
    A["검증된 원본 Plugin과 Skill 매니페스트"] --> B["등록·인벤토리·QA 초안"]
    B --> C["승인된 JSONL과 동결 계획"]
    C --> D["Windows 격리 Runtime과 실행 잠금"]
    D --> E["run_id별 불변 증거와 인덱스"]
    E --> F["결정적 검증"]
    E --> G["독립 LLM 평가"]
    F --> H["케이스 판정과 배치 집계"]
    G --> H
    H --> I["새 평가 ID로 증거 재생"]
```

| 단계 | 구현 및 검토 범위 |
| --- | --- |
| STEP 1–2 | 프로젝트 설정, Plugin 원본 등록, 파일 매니페스트·SHA-256, 원본/Runtime/아티팩트 분리. [등록 코드](../runners/registration.py) |
| STEP 3–5 | CLI 버전 고정, PowerShell/CMD 사전 점검, Skill 검색·주입 계측, 일회용 작업 공간, 타임아웃·재시도, 다중 케이스·보고서. [Runtime PoC](../reports/runtime-poc-report.md) · [STEP 5](../reports/step5-runtime-qa.md) |
| STEP 6 | 요구사항과 승인 계획, 로컬 초안과 기존 회귀 케이스 참조, 실행/종료 체크포인트, 해시 바인딩, 보존 실증거 재생. 초안 CLI는 파일 fixture 어댑터를 제공한다. [데이터 계약](../docs/step6-1-contract.md) · [초안 보고서](../reports/step6-3-draft-generation.md) · [실행 증거](../reports/step6-4-execution-evidence.md) · [예산과 오류 분류](../reports/step6-5-deterministic-validation.md) |
| STEP 7 | 문자열·헤딩·JSON 스키마·도구·증거 규칙, 버전 고정 LLM 루브릭·구조화 출력·인용 검증, Runtime 유효성 게이트, 필수/선택 통합 판정, 기존 기록과 연결된 재평가. [CLI와 판정 전이](../README.md#step-73-unified-evaluation) |
| STEP 8–10 | 이 체크아웃에서 독립 단계 설계서, 자동 수정·패치 승인·수정 후 회귀 파이프라인, 지속 재개 CLI, 배포 엔진 구현을 찾지 못했다. STEP 10.4 검증은 이번 보고서와 실행 증거에 남긴다. |

## 릴리스 기준과 남은 결함

| 검증 영역 | 상태와 근거 | 심각도 |
| --- | --- | --- |
| 자동 수정 및 수정 후 회귀 | `BLOCKED`. 설정의 3회 제한은 값 검사에 그치며 패치 적용, 검증, 롤백, 이력에 연결되지 않는다. 기존 회귀 fixture 검증은 통과했다. 자동 수정 실행 횟수는 0건이다. | P0 |
| 독립 LLM 평가 정확성 | `NOT_OBSERVABLE`. 모의 구조 검증, 타임아웃·API 오류, 인용 대조, 판정 충돌과 필수 실패 우선은 통과했다. 승인 모델을 이용한 의미 판정 정확성은 미확인이다. | P1 |
| Runtime 대상별 운영 범위 | Windows 읽기 전용과 고정 CLI에서 텍스트 케이스 및 Formatter `PASS`. 기본 PowerShell 필수 케이스 `BLOCKED`. 기본 설치의 CLI 버전 불일치도 별도 `BLOCKED` 기록으로 유지했다. | P1 |
| 장애 복구와 실행 재개 | 확정된 종료 후 새 시도, 중단 증거 보존, 미확정 종료 후 차단은 로컬 자식 프로세스 테스트로 확인했다. 열린 시도를 안전하게 정리하고 남은 케이스에서 자동 재개하는 기능은 이번 구현으로 검증할 수 없어 `BLOCKED`. | P1 |
| 반복 실행과 중복 방지 | 동일 루트 동시 실행 차단과 재평가 기록 분리는 확인했다. 같은 작업의 직렬 재호출이나 서로 다른 루트 간 중복 모델 호출의 멱등성은 구현에서 확인되지 않았다. | P1 |
| 시간·토큰·비용 | 시간·케이스·실행 횟수 제한은 통합 테스트 통과. 실제 사용량은 기록되며 LLM 응답에는 출력 상한이 있다. Runtime과 Judge를 합친 토큰·비용 강제 상한은 구현되어 있지 않고 비용은 `NOT_OBSERVABLE`이다. | P1 |
| 원본과 기대값 | 보호한 원본·작업 Skill·데이터셋·fixture 16개 파일의 전후 SHA-256 차이 0건. 변조·ID 불일치·승인 후 기대값 변경 차단 테스트 통과. [무결성 결과](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/integrity-final.json) | 확인 |
| 민감정보 | 구성된 키 리터럴을 대상으로 읽은 아티팩트 4,424개에서 일치 0건, 읽기 실패 0건. 알려진 키·패턴 마스킹은 모의 테스트로 확인했다. 비정형 비밀, 외부 서비스 보관 범위와 다른 계정의 자격증명은 이 스캔의 관측 범위 밖이다. [검색 집계](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/secret-scan-final.json) | P2 |
| 다른 Skill 기반 Plugin | Formatter 실실행과 2-Skill 정적 등록은 확인했다. 저장소의 기본 `inventory-fixture` 타깃은 인벤토리 전용이므로 `smoke`가 `skill_name` 누락으로 종료 2를 반환한다. 검증 전용 실행 설정에서만 Formatter 모델 케이스를 실행했다. [기본 CLI 진단](../artifacts/metadata/release-0.1.0-0910633bd97b41d78080cdb93ca745ea/smoke-other.stderr.log) | P2 |
| 운영 문서와 배포 형태 | 도움말, 등록, 초안, 동결, 실행, 규칙, 의미, 통합, 재평가 경로를 실행했다. 패키지에 운영 설정·대상 데이터가 없어 독립 wheel만으로는 전체 운영 흐름을 구성할 수 없다. 고정 CLI 사용과 검증 대상 소스 고정이 필요하다. | P2 |
| ChatGPT Host QA | `NOT_OBSERVABLE`. 앱·커넥터·호스트 UI 기반 동작은 Codex Runtime 검증과 분리한다. | 범위 외 |

P0는 요구된 운영 기능의 부재, P1은 Release를 막는 검증 또는 제어 공백, P2는 지원 범위와 운영 편의에 영향을 주는 제약이다.

## 운영 가이드

검증한 운영 단위는 Python 3.11 이상, 기존 저장소 체크아웃, Codex CLI `0.174.0`과 분리된 Windows QA 홈이다. 실제 실행 전에 `codex --version`과 QA 전용 인증을 확인한다. 자격증명은 승인된 비밀 저장소 또는 전용 Codex 로그인에서 공급한다. 계정 Skill 폴더가 비어 있어야 하며, 모델 주입 증거가 필요하면 `PLUGIN_QA_CAPTURE_TELEMETRY=1`을 설정한다. Windows 파일 격리 시험은 기존 전용 홈에서 `python -B tests/verify_step3.py --sandbox-actions`로 실행한다. [Windows 홈 및 환경](../README.md#isolation)

```powershell
python -B run_qa.py --help
python -B -m unittest discover -s tests -v
python -B run_qa.py --target prompt-coach --mode smoke --dataset datasets/prompt-coach/step5-runtime.jsonl
```

계획 기반 운영에서는 검토한 명세를 승인 ID로 고정한다. `--mode rules`는 기존 실행과 원래 데이터셋을 받아 모델 없이 다시 판정한다. `--mode evaluate` 또는 `--mode unified`에는 동결 계획, 승인 ID, 배치 ID, 승인 모델을 지정한다. 모의 검증은 별도 `--judge-fixture`로 실행한다. 재평가에는 `--previous-evaluation`을 추가하면 이전 평가에 연결하여 새 레코드를 저장한다. [동결과 승인 명령](../docs/step6-1-contract.md#승인과-실행) · [규칙 CLI](../README.md#step-71-rule-based-evaluation) · [통합 CLI](../README.md#step-73-unified-evaluation)

배치 판정과 종료 코드를 함께 확인한다. PowerShell 차단은 필수 셸 케이스에 국한해 보고한다. `launch-reservation.json`에 대응하는 확정 종료 기록이 없으면 같은 아티팩트 루트의 신규 실행이 차단된다. 기존 기록을 보존하고 프로세스·종료 증거를 확인할 수 있는 담당자에게 인계한다. 승인 ID나 데이터셋이 달라졌으면 기존 승인으로 실행하지 않는다.

## 다음 Release의 검증 조건

1. 제한된 수정 작업 공간, 검토된 패치와 롤백을 구현하고, 고정된 전체 회귀 데이터를 사용해 수정 전후 동작을 검증한다.
2. 실행·청구 단위의 멱등성 키, 미확정 실행 조사 기록과 안전한 재개, Runtime·Judge 공통 시간 및 토큰·비용 상한을 검증한다.
3. 승인된 Judge 모델로 기준별 참조 판정, 오류와 판정 불일치, 평가기 제어 시도에 대한 실호출 시험을 완료한다.
4. 지원할 Windows PowerShell 프로파일과 추가 Skill 설치 절차를 검증하고, 추적 가능한 코드 기준점과 운영 자료를 묶어 다시 검증한다.
