# AgentFabric seed 템플릿

`seed_profile.operation_structure`가 [`seed.py`](../tools/seed.py)에서 사용할 템플릿과 출력 경로를 정한다. 템플릿은 별도 버전 없이 최신본을 사용한다. `init`은 환경 루트의 `AGENTS.md`, `.gitignore`, `Makefile` 중 없는 파일만 만든다. `new`는 `Operations/<OperationName>/` 아래에 다음 파일을 만든다.

| 출력 파일 | 용도 |
|---|---|
| `README.md` | 목적·사용 방법·구조를 설명하는 한국어 안내 |
| `AGENTS.md` | 공통 규칙을 참조하고 고유 책임을 적는 영어 지침 |
| `PROJECT_STATE.md` | 최초 목표와 미구성·미수행 근거를 기록하는 영어 원장 |
| `config/core-adoption.json` | 형식 2의 `kernel` 채택 범위; 프로필과 역할은 실제 구현에 맞게 기록 |

`new`는 코드나 실행 환경을 만들지 않는다. 초안을 도메인에 맞게 고친 뒤 환경 루트에서 `python3 Core/tools/seed.py check <OperationName>`으로 검사한다. 실제 관찰 전에는 설치나 검증 완료를 기록하지 않는다. [공통 규칙](../docs/OPERATION_RULES.md)과 [상태 원장 문법](../docs/OPERATION_STATE.md)을 참고한다.

## 선택: Ontology 작성 공간

[온톨로지 README](ontology.README.md.in)와 [AGENTS](ontology.AGENTS.md.in)를 Operation의 `Ontology/README.md`, `Ontology/AGENTS.md`로 직접 복사한다. `@OPERATION_ID@`, `@OPERATION_NAME@`과 `@ONTOLOGY_SOURCE@`를 각각 ID, 이름, 기존 정의의 경로와 selector로 바꾼다. 원본이 없으면 새 권위자를 꾸며내지 않고 미구성으로 명시한다. `TERMS.md`, `RELATIONS.md`, `ALIGNMENTS.md`는 실제 정의나 정렬이 필요할 때만 작성한다. 초안은 발행이나 실행 채택의 증거가 아니다.
