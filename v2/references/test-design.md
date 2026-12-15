# 테스트 설계와 초안 검증

등록된 Skill의 출처 범위와 SHA-256이 확인된 발췌에서 요구사항을 추출한다. `must`, `should`, `forbidden` 및 관측 유형을 구분하고, 대상 Skill·요구사항 ID·원문 줄 범위를 기록한다. 각 사례의 단언을 연결된 요구사항과 실제 `expected_field`에 묶는다. 모호한 조건과 자동화할 수 없는 관측은 공백으로 남겨 승인 시 검토한다.

정상·예외·경계 사례를 각각 설계한다. 보존 회귀가 주어졌으면 기존 ID를 참조하며 원본 입력·기대값·출처를 복사해 수정하지 않는다. 비회귀 사례는 기존 ID와 충돌할 수 없다. 사례에 연결한 요구사항에는 해당 단언과 비어 있지 않은 루브릭이 필요하다. 건너뛴 사례는 필수 요구사항을 커버한 것으로 세지 않는다.

자동 초안의 결정론 필드는 `response_contains`, `response_excludes`다. 의미 판단 필드는 `required_behaviors`, `required_response_structure`, `forbidden_behaviors`, `expected_language`다. 다른 표현을 지원하는 미래 계약을 가정해 기존 초안 검증 범위를 확대하지 않는다. 호스트는 `schema_version: 1`, `requirements`, `cases`를 반환한다. 기존 승인·계획 생성은 Script가 별도로 수행한다. [기존 초안 검증](../../runners/drafting.py#L75) · [동결 계약](../../docs/step6-1-contract.md)
