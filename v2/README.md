# Plugin QA V2 실행 Core

이 패키지는 V1의 `run_qa.py`에 연결하지 않는다. Python 3.11 이상과 저장소의 기존 PyYAML 의존성을 사용한다. 저장소 루트에서 아래 명령으로 Registry와 단위 테스트를 실행할 수 있다.

```powershell
python -B -m v2.scripts.validate
python -B -m unittest discover -s v2/tests -v
```

| 영역 | 위치 · 사용 방식 |
| --- | --- |
| Skill/Command | [Skill 연결](skills/README.md), [Command Registry](registry/commands.yaml), `commands/<command-id>.md`. STEP 2 카탈로그의 Command ID 및 Skill 이름을 공유한다. [문서 로더](documents.py)는 선택한 업무의 명세·Skill·직접 참조만 가져온다. |
| Workflow/Policy | [STEP 3 Workflow](../docs/v2/workflow.yaml)와 [Loop Policy](../docs/v2/loop-policy.yaml)를 직접 읽는다. [정의 검증](definitions.py)이 Command·전이·카운터와 도달성을 점검한다. |
| Task Contract | [계약 검증](contracts.py)이 요청/결과, 해시, 참조, 인수 유형 및 모드별 필드를 검증한다. |
| Script | [정의 검증 CLI](scripts/validate.py), [등록](scripts/registration.py), [승인 계획 봉인](scripts/plan.py), [Runtime·규칙·Judge 검증](scripts/evaluation.py). 기존 Runtime 증거 검사와 인용 검증을 재사용한다. |
| State/Artifact | 운영자가 소유한 별도 디렉터리에 `state/state.sqlite3`와 `artifacts/`를 만든다. 저장소 내부에서 허용하는 기본 위치는 `v2/.local/` 하위다. 증거는 별도 바이트 저장소에 둔다. |
| Host Adapter | [제출용 메일박스](host_adapter.py)는 승인 상태 전이 없이 할당 Task를 조회하고 증거와 제안을 제출한다. 첫 연결은 [Codex Manager handoff](hosts/codex.md)다. |

## 공식 상태 갱신 경로

1. 운영자 제어기가 고정 승인 범위 키로 캠페인과 Workflow를 등록한다. 개별 단계는 승인된 입력·Task ID·슬롯·현재 체크포인트 revision으로 등록한다. 승인 발행 메서드는 신뢰된 운영자 인터페이스에서만 호출한다.
2. 호스트는 해당 Task의 `offer`, `capture`, `submit` 기능만 노출받는다. 같은 Task에는 업로드와 제출을 각각 한 번 기록하며 동일 내용의 재전달은 기존 결과를 사용한다. 호스트의 제출은 완료 결정이나 출처가 입증된 Runtime 영수증을 발행하지 않는다.
3. 실행이 허용되는 경우 신뢰된 실행 경계는 `reserve_attempt`가 커밋한 응답의 `created=True`를 받은 경우에만 해당 시도를 시작한다. 수집기는 증거를 작성하고 `settle_attempt`를 호출한다. 응답이 유실됐거나 처리 여부를 모르면 중복 예약을 피하고 증거를 복구한다. 원자적으로 커밋한 예약은 프로세스 재시작으로 소멸하지 않는다.
4. `finish_task`가 요청·증거·영수증을 다시 읽고 등록된 신뢰 검증기를 호출한다. 검증기가 반환한 `VerifiedOutcome`으로 결과 Schema, Workflow 전이, 상태 선행 조건을 검증하고 결과 참조·장부·체크포인트를 함께 커밋한다. 기본 제공 검증기는 등록, 계획 봉인, Runtime 확인, 규칙, Judge 및 통합 판정을 지원한다. 수리와 전체 회귀 검증기는 별도 연결 전에 `CAPABILITY_UNAVAILABLE`로 차단된다. 테스트 픽스처는 운영 등록 대상에서 제외한다.
5. `settle_attempt`는 반복된 확정 일시 오류, 적용된 한도, 처리 또는 종료 미확정에 대해 영수증에 연결된 중단 결정을 게시한다. `resume`은 체크포인트와 승인을 검증한다. 신뢰된 수집기가 `reconcile_attempt`로 슬롯·입력 해시·시도 번호가 일치하는 완료 영수증을 복구할 수 있다. 원래 미확정 영수증과 새 완료 영수증을 함께 보존하며 같은 시도를 다시 예약하지 않는다.

Python 객체의 네임스페이스는 보안 경계가 될 수 없다. 운영 배포에서는 제어기와 호스트 프로세스·파일 쓰기 권한을 분리하고, 호스트에는 요청/증거 인터페이스만 노출한다. SQLite·증거 폴더·Registry 및 신뢰된 수집기/검증기 코드는 호스트 계정에 쓰기 권한을 부여하지 않는다. Codex 어댑터는 stdin과 인수 배열을 준비하고 JSONL을 수집한다. 작업자의 샌드박스·ACL·프로세스 수명 주기는 실행 브로커에서 구성한다.

## 검증기 연결 계약

신뢰된 검증기는 `request, submission, attempts, artifacts`를 입력으로 받고 `VerifiedOutcome`을 반환한다. 결과 이벤트와 필수 증거 사실은 입력 텍스트의 선언을 복사해 만들지 않고 해당 Command의 승인 규칙과 관측 증거에서 도출해야 한다. 수리·회귀·불일치 검토의 계수 전이는 검증된 실패 서명·비교 신원·검토 신원의 해시를 요구한다. 등록의 `source_ref`는 `path`와 `manifest_sha256`를 가진 JSON 아티팩트이며, 설정과 메타데이터는 제어기가 승인한 같은 읽기 전용 루트에서 제공한다.

운영 계획 검증기는 등록본과 같은 프로젝트 루트에서 승인 명세와 데이터셋을 읽는다. Runtime 프로필은 승인한 증거 루트 ID와 정확한 실행 계획 참조를 봉인한다. Runtime·Judge 브로커는 검증기가 다시 읽을 실제 원문과 Trace를 신뢰된 시도 영수증에 연결한다. 현재 운영 검증은 단일 사례 체인을 대상으로 하며 전체 회귀는 사례와 투표별 결과를 연결하는 브로커가 필요하다.

Codex 제안의 메일박스 수집과 공식 판정은 별개다. 실세션 시작, Windows Runtime과 실행 증거 수집, 무인 일정, V1 기록의 일괄 변환은 별도 연결 작업이다. 실행 Core 내부에는 외부 LLM 호출 경로가 없다.
