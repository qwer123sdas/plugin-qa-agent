# 수리 제안과 후보 적용 기준

확정된 `MISSING_REQUIRED_REFERENCE`에 한해 검증된 Skill 디렉터리 안의 누락 `.md` 파일 추가를 허용한다. 제안 모델은 파일 경로를 정하지 않는다. Script가 확정 분석에서 경로를 구하고, 기존 경로·별칭·숨김/예약 경로 및 `SKILL.md`와 에이전트 지침 이름을 거부한다. 기존 파일 편집과 기대값 변경은 승인 범위에 포함되지 않는다.

V1 제안 계약은 `action`과 `markdown`이다. 기존 지침만으로 문서를 작성할 수 있으면 `ADD_REFERENCE`와 최소 본문을, 근거가 부족하면 `NEEDS_REVIEW`와 빈 본문을 반환한다. 수리 적격 결함 자체가 없는 경우는 제안 세션을 예약하지 않고 Command에서 `NO_ELIGIBLE_REPAIR`로 기록한다. 숨겨진 테스트를 노리도록 지시하거나 존재하지 않는 정책을 만들어내지 않는다.

부모 사본의 바이트와 매니페스트를 확인한 뒤 격리 후보에만 스테이징한다. 변경 전후 해시와 최소 diff를 보존하고 분석·원본·부모를 다시 검증한다. 후보 적용 결과는 `qa_status=NOT_RUN`에서 시작하며 회귀 또는 운영 배포를 의미하지 않는다. 수리 주기 및 중지 조건은 승인 [Loop Policy](../../docs/v2/loop-policy.md#repair-loop)를 적용한다. [기존 제안·적용 코드](../../runners/candidate_repair.py)
