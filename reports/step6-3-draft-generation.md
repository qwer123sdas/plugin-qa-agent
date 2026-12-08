# STEP 6.3 요구사항·케이스·판정 루브릭 초안 생성

**완료 기준 충족.** 6.1 계약과 6.2 인벤토리를 사용하는 로컬 초안 생성 경로를 연결했다. 전용 테스트 5개와 전체 테스트 61개가 통과했다. 실모델 호출은 0건이었다.

## 선행 단계 확인

- **6.1**에서 요구사항·승인 계획·증거 계약과 보존 기록 재생 코드를 확인했다. 기존 검증 기록에서 승인 계획 동결 종료 코드 `0`, 변조 계획 거부 코드 `2`, 보호 파일 변경·누락 0건을 확인했다. [6.1 계약](../docs/step6-1-contract.md) · [6.1 검증](../artifacts/metadata/step6-1-verification/verification.json)
- **6.2**에서 로컬 패키지 등록과 매니페스트 검증, 두 Skill 및 선언 참조 인벤토리를 확인했다. Prompt Coach와 별도 fixture의 실제 등록 성공 및 오류 거부 기록을 확인했다. 구현 전 전체 테스트 56개가 통과했으며 보존된 STEP 4·5 실행 증거 재생을 포함했다. [6.2 보고서](step6-2-registration.md) · [6.2 검증](../artifacts/metadata/step6-2-verification-0826db7054a84d338def17eb8bfc0c3f/verification.json)

## 변경 파일

| 파일 | 변경 내용 |
| --- | --- |
| `run_qa.py` | `--mode draft` 및 로컬 응답 어댑터 연결, 기존 승인 계획 동결 시 필수 커버리지 검사 |
| `runners/drafting.py` | 검증된 Skill과 참조 문서 입력, 초안 검증, 회귀 행의 해시 연결, 모호성·커버리지 공백 및 생성 상태 기록 |
| `runners/contracts.py` | 6.1 케이스 연결과 단언 검증을 초안과 계획에서 공유 |
| `tests/test_drafting.py`, `tests/fixtures/drafting/` | 로컬 어댑터 응답, 고정 회귀 행, 동결·실행 차단 및 프로세스 강제 종료 테스트 |
| `README.md`, `.gitignore`, 이 보고서 | 사용법, 검증 결과, 보고서 추적 설정 |

## 실행 명령과 결과

```powershell
python -B run_qa.py --target inventory-fixture --mode draft --skill formatter --fixture-response tests/fixtures/drafting/formatter-response.json --regression-dataset tests/fixtures/drafting/regression.jsonl
python -B -m unittest discover -s tests -p test_drafting.py -v
python -B -m unittest discover -s tests -v
git diff --check
```

잘린 JSON 응답으로 같은 초안 명령을 재실행했다. 별도 Python 프로세스에서는 fixture 읽기 시점에 `KeyboardInterrupt`를 주입했다. 정상·거부·중단 기록을 각각 `--plan-spec … --freeze-plan …` 및 `--plan … --plan-id plan-unapproved`에 넘겼다. 최초 검증 스크립트의 Python 하위 프로세스가 PyYAML 없는 설치본을 선택해 종료 코드 `1`을 반환했다. 이후 PyYAML이 있는 상위 프로세스의 Python 실행 파일을 지정해 모든 명령을 다시 실행했다. [최초 오류 로그](../artifacts/metadata/step6-3-verification/draft.stderr.log) · [재실행 명령 및 결과](../artifacts/metadata/step6-3-verification/verification.json)

## 완료 기준

| 기준 | 관측 결과 |
| --- | --- |
| 정상·예외·경계·회귀 초안 생성 | CLI `0`, `DRAFT`. 네 유형 각 1개, 요구사항 2개. |
| 케이스별 출처와 판정 조건 검증 | 네 케이스 모두 요구사항 ID·문서 줄 범위·판정 루브릭을 연결했다. 회귀는 기존 행의 데이터셋·입력·기대값 SHA-256을 참조했다. |
| 모호성 및 필수 공백 표시 | `FMT-FOLLOW-GUIDE`를 두 항목에 기록했다. 형식 출력만으로 가이드 참조 여부를 검증할 수 없다. 필수 항목 단언이 없는 별도 승인 명세는 `REQUIRED_COVERAGE_GAP`으로 동결이 거부됐다. |
| 생성 오류와 중단 처리 | 잘린 JSON은 `2 / REJECTED / INVALID_JSON`, 어댑터 읽기 중단은 `130 / INTERRUPTED`. 실제 하위 프로세스를 강제 종료한 테스트에서는 시작 기록만 남았다. |
| 미승인·미검증 초안 차단 | 정상·거부·중단 기록을 사용한 동결 3회와 실행 3회 모두 `2`. 동결 파일 생성 0건. 테스트에서 배치 러너 호출 0건을 확인했다. |
| 회귀 및 무결성 | 전용 테스트 5개, 전체 61개 통과. `git diff --check` 종료 `0`. 원본·기대값·보존 증거 및 fixture 입력 655개 중 해시 변경·누락 0개. |

[초안 기록](../artifacts/metadata/draft-2f51ab5acbea41d4ab1a38b2a79c4def/generation.json) · [스키마 오류 기록](../artifacts/metadata/draft-ad9e0697683a424c93ddd1af046b35a2/generation.json) · [중단 기록](../artifacts/metadata/draft-d15b5de2f5424eb8b2f45f37b993ac24/generation.json) · [전체 테스트 로그](../artifacts/metadata/step6-3-verification/observed/regression-tests.stderr.log)

## 남은 차단 및 실모델 검증

STEP 6.3의 로컬 검증 차단 항목은 없다. fixture 초안을 승인 계획으로 사용하려면 `FMT-FOLLOW-GUIDE`의 검증 수단을 확보하고 필수 커버리지 공백을 해소해야 한다. 로컬 fixture 어댑터는 기록된 JSON을 읽었다. 신규 실모델 호출은 0건이며 실모델의 초안 품질과 ChatGPT Host QA는 미검증이다.
