# Operation 문서 템플릿

Operation 작성에 직접 필요한 루트 문서 세 개와 온톨로지 작성 안내 두 개의 초안이다. 실행 프로그램이나 host 구성 도구가 아니며, 자동 생성 명령은 제공하지 않는다.

Durable Work를 채택할 때는 [실행 계약 지침](../docs/EXECUTION_MODEL.md)에 따라 WorkSpec·Manager 위임·독립 평가·Web 개입·공용 서비스 경계를 실제 Operation 문서에 구체화한다. 초안은 해당 책임을 설명하는 출발점이며 Worker나 서비스 운영을 구성하지 않는다.

Operation 초안은 monorepo `Sites/`의 필수 landing/wiki와 선택적인 usage/status/console을 설명한다. `/`는 전체 hub이며 각 Operation은 자기 내용·표현을 소유한다. Wiki는 목적·source map·입력/처리/출력·source/spec 참조·실제/계획 구분·접근 가능한 시각 설명을 담는다. Sites는 owner ExOps export만 표시하고 State나 효과를 소유하지 않는다. ExOps 노출·인증은 owner가 고르며 안전한 local 기본값, 묵시적 공개 bind 금지, 모드에 맞는 자동 browser 보호와 별도 권한 검사를 지킨다. 선택적 `OperationKit/`는 공용 ExOps/wiki 구현이며 Core 읽기에 필요 없다. 전용 outbound bot은 알림만 보내고 결정을 적용하지 않는다. 복사 후에도 wiki·선택 화면·bot·실제 채택은 미구성이다.

| 파일 | 용도 | 작성 언어 |
|---|---|---|
| [operation.README.md.in](operation.README.md.in) | 사람이 읽는 목적·사용 방법·구조 안내 | 한국어 |
| [operation.AGENTS.md.in](operation.AGENTS.md.in) | 해당 Operation의 기능·소유권·작업 지침 | 영어 |
| [operation.PROJECT_STATE.md.in](operation.PROJECT_STATE.md.in) | 최초 goal·미구성 상태·미수행 증거 | 영어 |
| [ontology.README.md.in](ontology.README.md.in) | Operation 내부 Ontology의 원본·용어·관계·정렬 작성 안내 | 한국어 |
| [ontology.AGENTS.md.in](ontology.AGENTS.md.in) | Ontology의 기능·소유권·사용 지침 | 영어 |

`@OPERATION_ID@`와 `@OPERATION_NAME@`을 실제 값으로 바꾼 후 Operation 내부의 `README.md`, `AGENTS.md`, `PROJECT_STATE.md`로 사용한다. 초기 상태를 설치·검증 완료로 바꾸려면 실제 소유자의 관찰이 있어야 한다. 기존 문서를 덮어쓰는 절차는 포함하지 않는다.

상태 문서의 역할·기존 directive 문법은 [Operation 상태 계약](../docs/OPERATION_STATE.md)을 따른다. 루트 PROJECT_STATE 하나만 authored coordination 원장이고, 증거 artifact와 생성된 읽기 전용 status는 선택 사항이다. 별도 PLAN/TASKS/STATUS/DECISIONS/VERIFICATION/HISTORY 문서를 필수로 만들지 않는다. 완료는 pass acceptance와 실제 확인 가능한 증거를 요구하며 매 편집마다 새로운 parsing/freshness gate를 추가하지 않는다.

Ontology 초안은 Operation의 `Ontology/README.md`와 `Ontology/AGENTS.md`에 맞게 사용하고, `@ONTOLOGY_SOURCE@`를 기존 정의의 원본 경로와 selector로 바꾼다. `TERMS.md`, `RELATIONS.md`, `ALIGNMENTS.md`는 필요한 정의를 작성할 문서이며 기존 registry를 복제하지 않는다. 진행 상태는 Operation 루트 PROJECT_STATE에 유지한다. 복사한 초안은 미구성 작성 입력이며, 온톨로지 발행·실행 채택·검증 완료를 뜻하지 않는다.
