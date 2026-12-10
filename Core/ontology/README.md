# AgentFabric 공통 온톨로지

[Core catalog](../contracts/catalog.json)의 `semantic_bundle`은 공통 프로토콜 의미의 원본이다. 패키지 `agentfabric.core.common`은 `kernel`에 속하며 현재 의미 버전은 `1.0.0`이다. 용어마다 `profile`이 있어 어느 프로필의 의미인지 알 수 있다. [생성된 번들](common.generated.json)은 용어·관계·증거 상태·기록별 필수 용어를 확인하는 로컬 자료다. 원본을 바꾼 뒤 `release.py generate`로 갱신하며 직접 편집하지 않는다.

## 사용하는 법

- `SemanticTerm` 스키마는 `agentfabric.core` 이름 공간을 예약하며 개별 용어의 목록을 고정하지 않는다. 용어 ID·소속 프로필·정의와 기록에 필요한 용어는 수신자가 자기 로컬 번들에서 확인한다. 누락된 의미를 네트워크에서 가져오지 않는다.
- Operation의 채택에는 별도의 의미 번들 pin이 없다. 기록이 정확한 해석 버전과 digest를 담는 경우에는 그 값을 로컬 번들과 검증한다. 의미 digest는 catalog의 `digest_policy`대로 canonical JSON으로 계산하며, 생성된 파일 바이트의 해시와는 다르다.
- `ownedBy`, `derivedFrom`, `evaluates` 같은 관계는 설명을 위한 것이다. 원본과 근거의 관계를 읽되, 같은 이름이나 유사성으로 진실성, 권한, 실행 성공을 판단하지 않는다. 누락된 증거와 부정적인 증거는 다르다.

## Operation에서 작성하기

[템플릿 사용 안내](../templates/README.md)에 따라 `Ontology/`를 선택적으로 열고 기존 정의 원본을 선언한다. 도메인 간 정렬은 목적과 방향을 먼저 명시하고, 변환·손실·역방향 사용·합성을 따로 검토한 뒤 참여자가 채택한다. `SemanticAssertion`은 Experience 출처가 있는 주장에 쓰며 일반 도메인 주장의 보편 저장 형식이 아니다. 정의 문서나 정렬 제안만으로 수신자의 허용 의미나 실행 권한이 늘어나지 않는다.
