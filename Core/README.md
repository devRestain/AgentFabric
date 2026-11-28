# AgentFabric Core

Core는 AgentFabric의 **seed**다. 모든 Operation은 Core의 구조에서 공통 Operation 구조를 얻는다. Core는 **AgentFabric 환경과 Operation Capsule을 정의하는 이식 가능한 계약 계층**으로 공통 계약·스키마·작성 지침·seed 템플릿과, Operation을 만들고 검사하는 도구를 제공한다. 실제 domain 실행, canonical state, host의 Runtime과 공용 서비스, Vault의 지식은 각 소유자가 관리한다. Core를 읽는 데는 아무 도구도 필요 없고, Operation seed와 검사에는 Python 3.12+ 표준 라이브러리만 쓴다. 상시 실행 프로그램·설치 패키지·컨테이너·외부 계정은 필요하지 않다.

사람은 이 README로 전체 기능과 책임을 살펴보고, 에이전트는 [AGENTS.md](AGENTS.md), [계약 catalog](contracts/catalog.json), 해당 디렉토리의 지침과 소유자의 상태 문서를 사용한다. README는 사람이 읽는 한국어 안내이고, AGENTS는 영어 작업 지침이며, PROJECT_STATE는 영어 machine-state 기록이다.

## Operation 만들기와 검사

저장소 루트에서 실행한다. 만드는 구조의 정의는 catalog의 `seed_profile.operation_structure`가 소유한다. 세 명령 모두 먼저 Core release를 검증하고, payload와 manifest가 다르면 중단한다.

```sh
python3 Core/tools/seed.py new <OperationName> [--id <operation_id>]
python3 Core/tools/seed.py check [<OperationName>]
python3 Core/tools/seed.py pin <OperationName>
```

| 명령 | 하는 일 |
|---|---|
| `new` | `Operations/<OperationName>/`의 README·AGENTS·PROJECT_STATE·`config/core-adoption.json`과 `Sites/<operation_id>/`의 최소 landing/wiki 원고를 만들고 `Sites/sites.json`에 등록한다. 이미 있는 것은 덮어쓰지 않는다 |
| `check` | 읽기 전용. 필수 파일, 상태 원장, 현재 release와 같은 Core pin, Sites 연결(등록 id마다 소유 Operation 하나), 금지 파일을 검사한다. 이름을 생략하면 모든 Operation과 Sites 등록을 검사한다 |
| `pin` | 한 Operation의 Core pin을 현재 release로 다시 채택한다. 소유자 검토 뒤에 실행하며 live State나 Runtime을 바꾸지 않는다 |

`new`는 코드·빌드 도구·State·Runtime·Vault를 만들지 않고 Sites 출력도 생성하지 않는다. 이어서 `make -C Sites build`를 실행한다.

## 목적별 기능과 파이프라인

아래 목록은 현재 48개 record와 주요 책임을 모두 포함한다. 계약의 존재는 실제 Operation 채택이나 운영 성공을 뜻하지 않는다. 현재 구현·설치·복구 증거는 해당 소유자의 상태와 보고서에서 확인한다.

| 목적 | 기능과 관련 record | 파이프라인과 채택 경계 |
|---|---|---|
| 정체성과 Capsule 선언 | `FabricIdentity`, `PrincipalBinding`, `OperationManifest` | 소유자 식별 → trusted principal 연결 → manifest와 exact pin 확인 |
| 버전과 바이트 식별 | `CoreRelease`, `CapabilityLock` | catalog → 파생 산출물 → manifest/digest → 정확한 지원 조합 선택 |
| 공통 의미와 검토 | `SemanticTerm`, `SemanticAssertion`, `SemanticAssertionReview` | 공통 의미 pin → 출처가 있는 주장 → 범위가 정해진 검토; 도메인 채택은 참여 소유자 결정 |
| 논리 자원과 host 연결 | `ResourceReference`, `ResourceBinding`, `HostBinding` | 논리 ID → private trusted binding → 현재 owner 권한과 backend capability 확인 |
| Gateway와 권한 | `InterOpsEnvelope`, `PolicyDecision`, `ErrorRecord` | identity·requester topology·pin·policy 확인 → owner handler → 상관된 응답 |
| 산출물과 증거 | `ArtifactReference`, `EvidenceObservation` | owner 저장 → digest/출처 고정 → 허용된 증거 export; 참조만으로 접근 권한을 주지 않음 |
| 진행·건강·수락 평가 | `StatusSnapshot`, `HealthReport`, `RunEvaluation` | 현재 관찰 → alive/ready/healthy 구분 → checkpoint 기준 평가 → stale/unknown을 보존하는 상태 표시 |
| 사람의 결정 | `HumanActionRequest`, `HumanActionResponse`, `SteeringDirective` | 요청 영속화 → Web/CLI/native 입력 → 정확한 대상 확인 → 접수·결정·안전한 적용 구분 |
| 효과 실행과 복구 | `ExecutionIntent`, `ExecutionReceipt`, `RecoveryMarker`, `ProcessObservation` | intent 저장 → fence/policy 확인 → 실행 → 결과 기록; 불확실하면 재시도 전 reconcile |
| Experience 교환 | `ExperienceSourceReference`, `ExperienceSourceEvent`, `ExperienceCandidate`, `ExperienceOutboxEntry`, `ExperienceDeliveryReceipt`, `ExperienceQueueMetrics` | owner 출처 → 최소화 → durable outbox → 수신자 admission → receipt/dedupe; 전달과 학습·채택 구분 |
| Graph 작성과 실행 | `GraphSpec`, `GraphNode`, `GraphEdge`, `GraphAssignment`, `GraphRunLock`, `GraphCheckpoint`, `GraphRunSnapshot`, `GraphSegment` | 허용된 구성과 사용자 pin → 불변 segment → owner 실행 → checkpoint 평가 → successor lineage |
| 목표·위임·계속 실행 | `WorkSpec`, `WorkRun`, `CompletionAssessment`, `RemainingWork` | 전담 Manager·필요 teammate 또는 단독 Officer → 독립 EvalOfficer → 동일 대상의 예산 내 후속 작업 또는 새 owner 판단 |
| Capability 공유와 채택 | `CapabilityRelease`, `CapabilityAdoptionLock`, `CapabilityPromotionReceipt` | 검토 → release → 실행하지 않는 materialization → 명시적 owner 승인 → lock 채택/rollback |
| 관찰과 알림 | `AlertEvent`, 기존 상태·Graph·human-action record | owner export → 읽기 전용 Kanban 또는 Operation별 outbound bot → owner 전송 결과; 전송은 사람의 결정이 아님 |
| Capsule 생명주기 | manifest·lock·health·recovery record와 lifecycle 계약 | 설치 → owner 승인 → 활성 세대 → start/readiness → drain/stop/recover → upgrade/decommission |
| 조립과 공통 포트 | `HostBinding`, `Identity`, `Composition`, `OwnerJournal`, `EffectExecutor`, `ProcessLifecycle`, `Transport`, `ReceiverStore`, `WorkExecution`, `WorkControl` | owner 의존성·trusted binding 주입 → 하나의 admission/journal 재사용; 조립 자체는 실행·권한 부여가 아님 |
| 상태 보존과 이동성 | retention·ownership·portability 계약 | 정의·영속 상태 보존 → Runtime 재구성 → host binding 재연결 → 단일 writer로 재개; Temporal 이력은 별도 |
| Operation seed | `seed_profile.operation_structure`, `templates/`, `tools/seed.py` | Core release 확인 → 공통 구조 생성·등록 → 적합성 검사 → 명시적 pin 재채택; seed는 구현·실행 채택이 아님 |

Capsule의 9개 논리 기능은 identity/manifest, domain, control/evaluation, Gateway, policy/authority, state/evidence, runtime lifecycle, experience extraction, human/observability다. 이는 필수 책임의 구분이며 agent·프로세스·컨테이너 개수를 강제하지 않는다. 한 결정적 프로그램이 여러 책임을 수행할 수 있다.

## 작성과 소유권

[Operation 작성 지침](docs/OPERATION_AUTHORING.md)에서 직접적인 사용자 요청과 작은 domain 결과부터 시작한다. 가장 작은 사용 가능한 owner workflow를 만들고, 실제 trust/effect 경계에서 필요한 검사를 적용한다. 관계없는 전역 준비 상태나 과거 완료 계획으로 일상 사용을 막지 않는다. [실행 모델](docs/EXECUTION_MODEL.md), [ExOps Gateway 계약](docs/EXOPS_GATEWAY.md), [공통 포트](docs/COMMON_PORTS.md), [48개 스키마](schemas/AGENTS.md), [seed 템플릿](templates/README.md)을 선택하고 [manifest](release/manifest.json)의 정확한 버전과 digest를 사용한다.

현재 Core·catalog·schema pin은 `0.25.0`이다(catalog의 Python binding 항목도 같은 번호를 쓰지만 유지 중인 참조 binding은 없다). 알 수 없는 major와 exact digest 불일치는 거부한다. monorepo의 모든 Operation pin은 현재 release와 같아야 하므로, Core를 바꾸는 변경은 같은 변경 안에서 `seed.py pin`으로 다시 채택한다. release와 pin은 소유자의 State pin을 자동으로 바꾸지 않는다.

[공통 온톨로지](ontology/README.md)는 semantic package `0.7.1`의 43개 용어·12개 관계·10개 의미 차원을 드러낸다. 원본은 catalog 하나이며 `ontology/common.generated.json`은 생성 표현이다. Operation은 자기 `Ontology/`에서 기존 registry를 참조하며 도메인 정의를 작성하고, 실제 package·정렬 채택과 진행은 해당 소유자가 기록한다.

기본 영속 저장소 `States/Operations/<operation_id>/`는 **해당 Operation이 소유하는 분리 가능한 저장소**다. 디렉토리가 Operation 코드 밖에 있어도 소유권은 바뀌지 않는다. 이동할 정의·canonical state·지속적인 outbox·미해결 결과·재개 상태, 재생성할 host Runtime, 다시 연결할 secrets·endpoint·장치·공용 서비스를 구분한다. Vault는 독립 관리 대상이다.

monorepo의 `Sites/` 디렉토리는 하나의 HTML 발행 공간이다. `/`는 AgentFabric 전체 hub, `/<operation_id>/`는 Operation landing, `/<operation_id>/wiki/`는 **필수** 초보자 친화 기술 wiki다. 각 Operation이 자기 내용과 표현을 소유하며 목적, source map, 입력·처리·출력, source/spec 참조, 실제 구현과 계획의 구분, 접근 가능한 시각 설명을 유지한다. usage/status/console은 선택 사항이며 실제 구현된 화면만 안내한다. Sites는 owner ExOps가 허용한 export만 소비하고 canonical State나 효과를 소유하지 않는다.

Wiki와 화면의 canonical 작성 원본은 `Sites/<operation_id>/_source` 안에 둔다. Operation은 논리적 내용 소유권과 domain 코드·spec을 유지한다. 변경은 루트 `AGENTS.md`의 Git workflow를 따른다. 제한된 source/spec 참조나 owner export로 해당 Operation만 build한다. 다른 site나 global hub는 매번 재작성하지 않고 hub build는 별도 작업으로 둔다. push·merge 자동화나 추가 orchestration은 필요하지 않다.

ExOps의 ingress·bind·노출·인증은 owner가 선택한다. 안전한 local 기본값을 유지할 수 있으나 loopback이나 무로그인이 공통 의무는 아니다. 공개 bind와 인터넷 접근은 묵시적으로 켜지 않는다. 선택한 모드에 맞는 Host·Origin·JSON mutation·CSRF 검사를 자동 적용하고 CORS는 명시적으로 허용한다. 로그인·session·token 등 인증은 현재 대상에 대한 owner 권한 검사를 대체하지 않는다. 모든 제어는 하나의 admission/journal을 재사용한다. 상태 화면이 있으면 관찰 시각, stale/unavailable, 진행, 대기 중 결정, 접수·적용·unknown을 구분한다.

현재 선택한 Sites 배포 방식은 server의 local upstream → Tailscale Serve → private tailnet이다. Tailscale 접근 경계를 쓰며 추가 로그인/token framework는 의무가 아니다. Funnel이나 자동 외부 공개는 포함하지 않는다. 이 계약 설명만으로 실제 Serve 실행을 주장하지 않는다.

monorepo의 `OperationKit/` 디렉토리는 선택적 공용 ExOps/wiki 구현을 소유한다. Core를 읽는 데 설치할 패키지는 없고, policy·domain adapter·내용·채택은 각 Operation이 소유한다.

공용 Discord transport는 Operation마다 서로 다른 outbound bot identity를 private host 설정으로 연결한다. Host는 token·connection·rate limit을, Operation은 routing·공개 정책·durable notice intent·결과를 소유한다. 알림은 admitted Web/native 제어로 연결하며 message·reaction·button·방문은 결정을 적용하지 않는다. 모든 인증된 Operation은 sender의 명시적 `INTEROP_REQUEST` 범위와 recipient 승인을 받아 요청할 수 있다. KnowledgeOS·HermesTrace·ExecutiveOffice는 설명적인 routing 역할일 뿐 권한을 주지 않는다. Experience 수신·검토를 맡을 HermesTrace는 계획 단계의 Operation이며, ExecutiveOffice는 아직 Operation이 없는 예약 identity다. 목적·범위·expiry·correlation·payload/digest·exact pin과 one-hop 제한, Experience 경계는 유지한다. 표준 제출 대상도 양쪽 owner policy로 정한다.

Host는 Temporal Service·PostgreSQL과 제한된 transport를, Operation은 Workflow·Worker·Profile binding과 ExOps를 소유한다. Temporal 이력과 Operation State는 별도 저장소다. State 폴더 복사만으로 실행 이력이 이동하지 않으며 계약이나 합성 참조는 실제 서비스·device 운영을 증명하지 않는다.

## 디렉토리 구성과 개발 자료

| 위치 | 내용 |
|---|---|
| `contracts/` | 규범 정의 catalog와 소유권 index |
| `schemas/`, `ontology/` | catalog에서 파생한 스키마와 공통 의미 view |
| `docs/` | 채택 지침 |
| `templates/` | Operation seed 템플릿 |
| `tools/` | seed·release·상태 원장 검사 도구 |
| `release/` | release manifest |

디렉토리 구성은 AgentFabric monorepo checkout이 제공하며 별도 설정 script나 경로 설정 파일이 없다([Host layout 지침](docs/HOST_LAYOUT.md)). Temporal·Hermes 같은 host 의존성 준비는 Core 밖의 최상위 `Host/`가 담당하며([안내](../Host/README.md)), Core를 읽거나 Operation을 seed하는 데 필요하지 않다.

유지되는 상세 이력은 최신 100개, 미처리 요청과 dedupe는 12시간을 기본으로 한다. 필요한 active state와 미해결 효과의 최소 identity/digest/fence는 owner가 해결할 때까지 보존한다. 이 정책은 자유로운 `Tmp/` 초안에 일괄 적용하는 보존 규칙이 아니다.

Core release는 저장소 루트에서 `python3 Core/tools/release.py`로 검증한다. 도구와 템플릿을 포함해 payload byte가 바뀌면 `python3 Core/tools/release.py bump <version>`으로 버전 pin을 올리고 `--write`로 manifest를 고정한 뒤, 같은 변경 안에서 각 Operation을 `seed.py pin`으로 다시 채택한다. 숨김 파일과 `__pycache__`는 release에 들어가지 않는다. 도구의 test는 `python3 -B -m unittest discover -s Core/tools -v`로 임시 복사본에서 실행한다. schema·ontology generator와 참조 구현은 현재 유지하지 않는다. Operation 작성과 무관한 실험·초안·중간 검증은 `Tmp/`에 두며 추적 파일에서 참조하지 않는다. 실제 설치·실행·migration·외부 서비스·다른 host 운영은 해당 작업의 증거가 필요하다.

현재 adoption은 owner 증거로 판단한다. active/unresolved pin에 필요한 artifact와 역사적 증거는 보존하되 과거 계획을 새 실행 권한으로 사용하지 않는다.

## Git으로 다른 머신에 가져오기

Core는 따로 가져오지 않는다. AgentFabric monorepo 전체를 clone한다.

```sh
git clone <AgentFabric-저장소-URL> AgentFabric
cd AgentFabric
python3 Core/tools/release.py
```

checkout이 `Core/`, `Host/`, `OperationKit/`, `Operations/`, `Sites/`와 `States/`, `Vaults/`, `Runtimes/`, `Tmp/` 디렉토리를 제공한다. 뒤의 네 디렉토리는 빈 디렉토리만 추적하며 내용은 각 machine이 소유한다. State·Runtime·서비스·credential은 clone에 포함되지 않고, Vault 지식은 별도 관리하는 Vault 저장소를 `Vaults/` 아래에 clone한다.

Git 설정은 저장소 루트의 `.gitignore`와 `.gitattributes`가 담당한다. LF 유지 규칙 덕분에 manifest digest를 byte 단위로 재현할 수 있다. 다른 파일 속 비밀정보는 자동 보호되지 않으므로 커밋 전에 확인한다. branch·worktree·PR은 루트 `AGENTS.md`의 Git workflow를 따른다.
