# Operation 문서 템플릿

Operation 작성에 직접 필요한 루트 문서 세 개와 온톨로지 작성 안내 두 개의 초안이다. 실행 프로그램이나 host 구성 도구가 아니며, 자동 생성 명령은 제공하지 않는다.

Durable Work를 채택할 때는 [실행 계약 지침](../docs/EXECUTION_MODEL.md)에 따라 WorkSpec·Manager 위임·독립 평가·Web 개입·공용 서비스 경계를 실제 Operation 문서에 구체화한다. 초안은 해당 책임을 설명하는 출발점이며 Worker나 서비스 운영을 구성하지 않는다.

Operation 초안은 `frontend/`의 HTML·JavaScript 상태/관리 원본, 기존 ExOps를 통한 기능 제어와 domain native client 경계, 오래된/사용 불가 관찰과 접수·적용·알 수 없는 결과의 구분을 설명한다. 전용 outbound Discord bot은 재개·승인 필요 알림을 승인된 Web 또는 native 제어로 연결하고 결정 권한은 갖지 않는다. 초안은 framework나 실행 scaffold를 추가하지 않으며, 복사한 뒤에도 화면·bot·실제 채택은 미구성이다.

| 파일 | 용도 | 작성 언어 |
|---|---|---|
| [operation.README.md.in](operation.README.md.in) | 사람이 읽는 목적·사용 방법·구조 안내 | 한국어 |
| [operation.AGENTS.md.in](operation.AGENTS.md.in) | 해당 Operation의 기능·소유권·작업 지침 | 영어 |
| [operation.PROJECT_STATE.md.in](operation.PROJECT_STATE.md.in) | 최초 goal·미구성 상태·미수행 증거 | 영어 |
| [ontology.README.md.in](ontology.README.md.in) | Operation 내부 Ontology의 원본·용어·관계·정렬 작성 안내 | 한국어 |
| [ontology.AGENTS.md.in](ontology.AGENTS.md.in) | Ontology의 기능·소유권·사용 지침 | 영어 |

`@OPERATION_ID@`와 `@OPERATION_NAME@`을 실제 값으로 바꾼 후 Operation 내부의 `README.md`, `AGENTS.md`, `PROJECT_STATE.md`로 사용한다. 초기 상태를 설치·검증 완료로 바꾸려면 실제 소유자의 관찰이 있어야 한다. 기존 문서를 덮어쓰는 절차는 포함하지 않는다.

Ontology 초안은 Operation의 `Ontology/README.md`와 `Ontology/AGENTS.md`에 맞게 사용하고, `@ONTOLOGY_SOURCE@`를 기존 정의의 원본 경로와 selector로 바꾼다. `TERMS.md`, `RELATIONS.md`, `ALIGNMENTS.md`는 필요한 정의를 작성할 문서이며 기존 registry를 복제하지 않는다. 진행 상태는 Operation 루트 PROJECT_STATE에 유지한다. 복사한 초안은 미구성 작성 입력이며, 온톨로지 발행·실행 채택·검증 완료를 뜻하지 않는다.
