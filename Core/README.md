# AgentFabric Core

Core는 **AgentFabric 환경과 Operation Capsule을 정의하는 이식 가능한 정적 계약 계층**이다. 공통 계약·스키마·작성 지침·문서 템플릿을 제공한다. 실제 domain 실행, canonical state, host의 Runtime과 공용 서비스, Vault의 지식은 각 소유자가 관리한다. Core를 읽거나 계약에 맞춰 Operation을 작성하는 데 상시 실행 프로그램·Python 패키지·컨테이너·외부 계정은 필요하지 않다.

사람은 이 README로 전체 기능과 책임을 살펴보고, 에이전트는 [AGENTS.md](AGENTS.md), [계약 catalog](contracts/catalog.json), 해당 디렉토리의 지침과 소유자의 상태 문서를 사용한다. README는 사람이 읽는 한국어 안내이고, AGENTS는 영어 작업 지침이며, PROJECT_STATE는 영어 machine-state 기록이다.

## 목적별 기능과 파이프라인

아래 목록은 현재 48개 record를 모두 포함한다. “정적 계약 + 로컬 참조”는 Core 안에 계약이 있고 개발 workspace의 Tmp에 선택적 구현이 있다는 뜻이다. 그 참조 구현의 관찰은 실제 Operation 채택이나 다른 host의 운영 증거와 구분한다.

| 목적 | 기능과 관련 record | 파이프라인 | 현재 상태와 강화가 필요한 부분 |
|---|---|---|---|
| 정체성과 Capsule 선언 | `FabricIdentity`, `PrincipalBinding`, `OperationManifest` | 소유자 식별 → 신뢰된 principal 연결 → manifest 선언 → exact pin 확인 | 정적 계약 + 합성 identity 참조. 실제 identity·폐기·재연결은 소유자 구현 필요 |
| 버전과 바이트 식별 | `CoreRelease`, `CapabilityLock` | catalog → 파생 산출물 → manifest/digest → 지원 조합 선택 → 실행 pin | 정적 계약 + 재현 가능한 로컬 산출물. 원격 발행자 신뢰는 배포 필요 발생 시 결정 |
| 공통 의미와 검토 | `SemanticTerm`, `SemanticAssertion`, `SemanticAssertionReview` | catalog 의미 → 생성 표현 → 정확한 pin 참조; Experience 출처 주장 → 범위가 정해진 검토 | 공통 온톨로지와 Operation 작성 공간 + 결정적 검증 참조. 일반 도메인 package 로딩과 실제 정렬 채택은 후속 구현 |
| 논리 자원과 host 연결 | `ResourceReference`, `ResourceBinding`, `HostBinding` | owner/kind/logical ID → 신뢰된 private binding → backend capability 확인 → owner 자원 사용 | 정적 계약 + 로컬 파일시스템 참조. 실제 host별 저장·process 보장은 별도 증거 필요 |
| Gateway와 권한 | `InterOpsEnvelope`, `PolicyDecision`, `ErrorRecord` | ingress identity → requester topology → pin/semantic/policy 확인 → owner handler → 상관된 응답 | 정적 계약 + 주입형 로컬 Gateway. idempotency scope, timeout, 오류 코드 일치의 후속 보강 필요 |
| 산출물과 증거 | `ArtifactReference`, `EvidenceObservation` | 결과 생성 → owner 저장 → digest/출처 고정 → 승인된 범위의 증거 export | 정적 계약 + 합성 증거 참조. 실제 증거 보존·접근성·폐기 검증 필요 |
| 진행·건강·수락 평가 | `StatusSnapshot`, `HealthReport`, `RunEvaluation` | owner 실행 관찰 → alive/ready/healthy 구분 → checkpoint 기준 평가 → 상태 projection | 정적 계약 + 로컬 평가 참조. 프로세스 종료와 acceptance pass를 구분하고 실제 domain oracle 필요 |
| 사람의 결정 | `HumanActionRequest`, `HumanActionResponse`, `SteeringDirective` | owner 요청 영속화 → 신뢰된 Web/CLI 입력 → exact target/control revision 확인 → 결정 접수 → 안전한 적용 | 정적 계약 + owner journal 참조. 접수·승인·적용을 구분하며 실제 ingress와 durable delivery는 후속 채택 |
| 효과 실행과 복구 | `ExecutionIntent`, `ExecutionReceipt`, `RecoveryMarker`, `ProcessObservation` | 승인된 intent 저장 → 현재 fence/policy 확인 → adapter 실행 → 결과 저장 → 불확실하면 reconcile | 정적 계약 + 합성 effect/process 포트. 실제 process fencing·전원 장애·외부 효과는 후속 검증 |
| Experience 교환 | `ExperienceSourceReference`, `ExperienceSourceEvent`, `ExperienceCandidate`, `ExperienceOutboxEntry`, `ExperienceDeliveryReceipt`, `ExperienceQueueMetrics` | owner 기록 참조 → 분류/최소화 → durable outbox → 수신자 admission → receipt/dedupe | 정적 계약 + 로컬 HermesTrace Inbox 참조. 안전하게 적용된 owner CANCEL만 `cancellation`/`aborted`로 관찰하며, 실제 네트워크 transport와 심사·승격은 별도 채택 |
| Graph 작성과 실행 | `GraphSpec`, `GraphNode`, `GraphEdge`, `GraphAssignment`, `GraphRunLock`, `GraphCheckpoint`, `GraphRunSnapshot`, `GraphSegment` | 허용된 Manager 구성과 사용자 pin → 불변 segment → owner 실행 → checkpoint 평가 → successor lineage | 정적 계약 + 기존 결정적 runner·새 순차 Work 데이터 검증. Temporal–LangGraph binding과 실제 재개는 후속 검증 |
| 목표·위임·계속 실행 | `WorkSpec`, `WorkRun`, `CompletionAssessment`, `RemainingWork` | Operation 작업 수락 → 전담 Manager와 필요한 teammate 또는 단독 Officer → 독립 EvalOfficer 검증 → 동일 대상의 예산 내 후속 작업 또는 Director·사용자 판단 → WorkResult | 정적 계약 + 합성 계약 흐름. 실제 Workflow·Worker·Profile Activities와 서비스 복구는 미구현 |
| Capability 공유와 채택 | `CapabilityRelease`, `CapabilityAdoptionLock`, `CapabilityPromotionReceipt` | candidate → 기술 검증/검토 → release → inert materialization → owner 승인 → lock 채택/rollback | 정적 계약 + 합성 발행/채택 참조. lock history 용량·현재 승인·실제 발행자 신뢰 보강 필요 |
| 관찰과 알림 | `AlertEvent`, 기존 상태·Graph·human-action record | 현재 owner 상태 → 공개/대상 정책 → 읽기 전용 Kanban 또는 outbound briefing → 전송 결과 | 로컬 Kanban + 추상 Discord 포트. 실제 메시지/API/client는 미구현. 전송 성공은 사람이 읽었다는 증거가 아님 |
| Capsule 생명주기 | 기존 manifest·lock·health·recovery record와 lifecycle 계약 | inert 설치 → owner 승인 → 활성 세대 → start/readiness → drain/stop/recover → upgrade/decommission | 로컬 record 기반 참조. 실제 프로세스 adapter, 재구성, 단일 canonical writer 보장 필요 |
| 조립과 공통 포트 | `HostBinding`, `Identity`, `Composition`, `OwnerJournal`, `EffectExecutor`, `ProcessLifecycle`, `Transport`, `ReceiverStore`, `WorkExecution`, `WorkControl` | owner가 의존성 선택 → trusted binding 주입 → port 조립 → domain 사용 | 기존 8개 포트와 명시적 로컬 factory, 새 Work 포트 2개는 계약 정의. 조립 자체는 실행·권한·운영 채택을 의미하지 않음 |
| 상태 보존과 이동성 | retention·ownership·portability 계약 | Operation 정의/영속 상태 보존 → Runtime 재구성 → host binding 재연결 → owner 권한으로 재개 | 책임 구분은 채택됨. export/import와 실제 이동은 미구현. canonical writer 중복 활성화 방지 필요 |
| Bootstrap | 다른 host에 Operation이 착륙할 AgentFabric 환경을 마련하는 추상 기능 | Core 계약을 다른 host의 착륙 환경에 반영 | **추상·낮은 우선순위. 실제 다른 host가 필요해질 때 구현** |

Capsule의 9개 논리 기능은 identity/manifest, domain, control/evaluation, Gateway, policy/authority, state/evidence, runtime lifecycle, experience extraction, human/observability다. 이는 필수 책임의 구분이며 agent·프로세스·컨테이너 개수를 강제하지 않는다. 한 결정적 프로그램이 여러 책임을 수행할 수 있다.

## 작성과 소유권

[Operation 작성 지침](docs/OPERATION_AUTHORING.md)에서 직접적인 사용자 요청과 작은 domain 결과부터 시작한다. [실행 모델](docs/EXECUTION_MODEL.md), [ExOps Gateway 계약](docs/EXOPS_GATEWAY.md), [공통 포트](docs/COMMON_PORTS.md), [48개 스키마](schemas/AGENTS.md), [Operation 문서 템플릿](templates/README.md)을 선택하고 [현재 manifest](release/manifest.json)의 정확한 버전과 digest를 사용한다. 현재 Core·schema·reference binding은 `0.19.0`이며 WorkSpec의 선택적 방법 참조는 Operation이 소유한 방법과 실행 권한을 고정한다. 기존 Operation의 source 채택과 실제 owner State의 pin 전환은 별개이며 자동 갱신하지 않는다.

`0.19.0`은 기존 48개 record를 유지하면서 Experience의 `cancellation` 분류와 기존 `aborted` outcome의 대응을 정의한다. 생산자는 실제로 수락·적용된 owner CANCEL, 성공한 control receipt, 정확한 이전·취소 WorkRun과 안전한 effect 경계를 기존 계약으로 확인해야 한다. 별도 증명 record를 추가하지 않고 기존 `source_record`와 `ArtifactReference`로 출처를 연결한다. 프로세스 종료·Worker 장애·Activity 취소·명령 접수·알 수 없는 효과는 이 분류가 아니며, 취소는 효과 rollback이나 acceptance pass를 뜻하지 않는다.

[공통 온톨로지](ontology/README.md)는 semantic bundle `0.7.0`의 43개 용어·12개 관계·10개 의미 차원을 모두 드러낸다. 기존 용어 정의는 유지하고 Work·위임·평가·steering 의미를 추가했다. 원본은 catalog 하나이며 `ontology/common.generated.json`은 생성한 표현이다. Operation은 자기 `Ontology/`에서 기존 registry를 참조하며 용어·관계·필요한 정렬을 작성한다. 정의 작성과 런타임 package 채택은 구분하고, 진행은 해당 Operation의 PROJECT_STATE에 기록한다.

기본 영속 저장소 `States/Operations/<operation_id>/`는 **해당 Operation이 소유하는 분리 가능한 저장소**다. 디렉토리가 Operation 코드 밖에 있어도 소유권은 바뀌지 않는다. 이동할 정의·canonical state·지속적인 outbox·미해결 결과·재개 상태, 재생성할 host Runtime, 다시 연결할 secrets·endpoint·장치·공용 서비스를 구분한다. Vault는 독립 관리 대상이다.

공용 Discord transport는 host의 `Services/` 책임이고, routing·공개 정책·durable delivery intent·결과는 Operation 책임이다. 일반 Operation은 내부적으로 domain 실행을 완결하며, 초기 InterOps 요청자는 KnowledgeOS·HermesTrace·ExecutiveOffice로 제한된다. 직접 사용자 접근, 읽기 전용 Kanban, outbound-only Discord를 유지한다.

선택한 실행 구조에서 host는 Temporal Service·PostgreSQL과 제한된 client transport를 맡고, 각 Operation은 Workflow·Worker·Profile binding과 Web/ExOps를 맡는다. Temporal 이력과 Operation State는 별도 저장소다. Operation State를 복사하는 것만으로 실행 이력이 함께 이동하지 않는다. 새 계약·합성 참조가 실제 Temporal·Tailscale·Discord 운영을 구성하지는 않는다.

## 디렉토리 설정과 개발 자료

[Host layout 지침](docs/HOST_LAYOUT.md)의 기존 선택적 `setup-host.sh`는 현재 디렉토리와 상대 경로 설정만 마련한다. host layout `1.0.0`과 기존 동작을 유지한다. Bootstrap의 명령·자동화·host 전용 템플릿은 실제 다른 host가 필요해질 때 구체화한다.

유지되는 상세 이력은 최신 100개, 미처리 요청과 dedupe는 12시간을 기본으로 한다. 필요한 active state와 미해결 효과의 최소 identity/digest/fence는 owner가 해결할 때까지 보존한다. 이 정책은 자유로운 Tmp 초안에 일괄 적용하는 보존 규칙이 아니다.

개발 workspace의 `Tmp/CoreDevelopment/`에는 선택적 참조 구현·generator·검증·산출물 이력이 있고, `Tmp/ReferenceCapsule/`에는 폐기 가능한 합성 workflow가 있다. Operation 작성과 무관한 미정리 파일·실험·중간 검증도 `Tmp/`에 둔다. Git에서 수정 중이라는 이유로 유지 소스를 옮기지 않는다. 실제 설치·실행·migration·외부 서비스·다른 host 운영은 해당 작업의 증거가 필요하다.

## Git으로 다른 머신에 가져오기

이 디렉토리는 `Core/`만 포함하는 독립 Git 저장소로 관리한다. 계약·생성 스키마·온톨로지·문서·템플릿·release manifest와 `setup-host.sh`를 함께 버전 관리한다. `.gitignore`는 host 메타데이터, 로컬 편집기 설정과 환경변수·키 파일을 제외하고, `.gitattributes`는 텍스트를 LF로 유지한다. 비밀정보가 다른 파일에 들어 있으면 자동으로 보호되지 않으므로 커밋 전에 내용을 확인한다.

GitHub에 빈 저장소를 만든 뒤, 이 디렉토리에서 최초 커밋과 원격 연결을 수행한다.

```sh
git add .
git diff --cached
git commit -m "Initial AgentFabric Core"
git remote add origin <GitHub-저장소-URL>
git push -u origin main
```

다른 머신에서는 원하는 Fabric 루트에서 다음 명령을 실행한다.

```sh
git clone <GitHub-저장소-URL> Core
```

clone에는 Operation·State·Runtime·서비스·Vault나 개발 workspace의 `Tmp/`가 포함되지 않는다. Core의 정적 자료는 그대로 사용할 수 있고, 선택적 host 디렉토리 설정은 [Host layout 지침](docs/HOST_LAYOUT.md)을 따른다.
