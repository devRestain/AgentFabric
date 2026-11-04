# AgentFabric 공통 온톨로지

여러 Operation이 함께 사용하는 프로토콜의 뜻을 확인하는 공간이다. 공통 의미의 원본은 [Core catalog](../contracts/catalog.json)의 `semantic_bundle` 하나다. [common.generated.json](common.generated.json)은 그 객체를 그대로 생성한 배포용 표현이며, 별도로 편집하지 않는다.

패키지는 `agentfabric.core.common`, namespace는 `agentfabric.core`, 의미 버전은 `0.7.1`이다. 이 patch는 오래된 구현 진행 메타데이터만 제거하며 43개 용어·12개 관계의 정의와 각 용어 pin은 바꾸지 않는다. 정확한 semantic digest는 [CoreRelease schema](../schemas/CoreRelease.schema.json)의 `properties.semantic_digest.const`로 확인한다. [release manifest](../release/manifest.json)는 catalog와 생성 파일의 정확한 바이트를 고정한다. 생성 파일 자체의 파일 hash와 의미 객체를 canonical JSON으로 계산한 semantic digest는 계산 대상이 다르다.

Core는 공통 프로토콜 용어를 관리한다. 각 Operation은 자기 도메인의 용어·관계·주장을 관리하고, 도메인 사이의 정렬은 참여 소유자가 목적과 범위를 정하여 채택한다. 같은 이름, 검색 유사도, 계층 관계나 온톨로지 소속만으로 의미의 교환 가능성·진실성·권한을 확정하지 않는다.

## 목적별 공통 용어 전체 목록

아래 용어 식별자는 모두 `agentfabric.core.` 접두사를 갖는다. 총 43개 용어를 기존 S01–S10의 10개 차원으로 묶었다. 한국어 설명은 원본을 읽기 위한 안내이며, 정확한 기술 정의는 catalog를 따른다.

| 차원과 목적 | 용어 | 사용하는 뜻 |
|---|---|---|
| S01 정체성 | `fabric_identity` | 하나의 AgentFabric 조정 영역 식별 |
| S01 정체성 | `operation_identity` | 도메인 Operation의 정체성과 권한 경계 |
| S01 정체성 | `instance_identity` | Operation의 특정 실행 인스턴스 식별 |
| S01 정체성 | `authenticated_principal` | 신뢰한 인증 경로로 확인한 요청 주체 |
| S01 정체성 | `operation_manifest` | Operation이 선언한 계약과 능력 |
| S02 의미 식별과 pin | `semantic_term` | 소유자를 밝힌 안정적인 의미 식별자 |
| S02 의미 식별과 pin | `semantic_package_pin` | 해석에 사용하는 정확한 패키지 버전과 digest |
| S03 자원과 증거 | `logical_resource` | 실제 host 경로와 구분한 논리 자원 |
| S03 자원과 증거 | `evidence_availability` | 근거의 제공·부재·불명확 상태를 구분 |
| S03 자원과 증거 | `artifact_reference` | 소유자가 관리하는 산출물 참조 |
| S04 정책과 교환 | `policy_action` | 소유자 정책이 판단하는 요청 행동 |
| S04 정책과 교환 | `interop_message` | 소유자 Gateway를 통과하는 제한된 교환 |
| S04 정책과 교환 | `execution_intent` | 실행 전에 소유자가 기록한 정확한 효과 의도 |
| S04 정책과 교환 | `execution_receipt` | 의도와 상관된 실행 또는 복구 결과 |
| S04 정책과 교환 | `process_observation` | 고정한 프로세스 세대에 대한 관찰 |
| S04 정책과 교환 | `recovery_marker` | 불확실한 결과를 조정할 때까지 유지하는 최소 식별 정보 |
| S05 작업과 평가 | `work_objective` | 수행할 작업의 목적 |
| S05 작업과 평가 | `run_outcome` | 실행의 결과 |
| S05 작업과 평가 | `run_evaluation` | 명시적인 소유자 기준으로 평가한 결과 |
| S05 작업과 평가 | `work_spec` | Director가 수락한 불변 목표·기준·위임·예산 revision |
| S05 작업과 평가 | `work_run` | Temporal Run ID와 구분한 소유자 실행 aggregate |
| S05 작업과 평가 | `acceptance_criterion` | 정확한 revision으로 해석하는 수용 기준 |
| S05 작업과 평가 | `completion_assessment` | 모든 기준의 충족·미충족·미실행과 근거를 연결한 독립 판정 |
| S05 작업과 평가 | `remaining_work` | 최신 판정의 미충족·미실행 기준과 추가 작업 |
| S04 정책과 교환 | `director_admission` | 목표·기준·주요 변경을 수락하는 논리 책임 |
| S06 인간 제어 | `human_request` | 정확한 소유자 대상에 대한 인간 제어 요청 |
| S06 인간 제어 | `human_response` | 요청과 연결된 인간의 제출 응답 |
| S06 인간 제어 | `steering_directive` | 정확한 실행 대상으로 접수·적용을 구분하는 제어 의도 |
| S07 경험과 검토 | `experience_candidate` | 출처를 밝힌 제한된 경험 후보 |
| S07 경험과 검토 | `semantic_assertion` | 출처·근거·해석을 연결한 별도의 후보 주장 |
| S07 경험과 검토 | `assertion_review` | 정확한 주장에 대한 범위가 정해진 검토 |
| S08 배포와 채택 | `release_pin` | 변경 불가능한 배포 내용의 식별 |
| S08 배포와 채택 | `capability_release` | 공개된 재사용 능력의 특정 배포본 |
| S08 배포와 채택 | `capability_adoption` | 소비 Operation이 명시적으로 채택한 능력 |
| S09 Graph 실행 | `graph_spec` | 입력·출력과 적용 범위를 가진 작업 흐름 정의 |
| S09 Graph 실행 | `graph_assignment` | 소유자가 허용한 노드·executor·역할·능력의 연결 |
| S09 Graph 실행 | `execution_plan` | 정확한 Graph와 배정을 기반으로 고정한 실행 계획 |
| S09 Graph 실행 | `graph_checkpoint` | 배정 세대와 해석 pin을 유지하는 소유자 실행 기록 |
| S09 Graph 실행 | `graph_segment` | 불변 GraphRun과 입력·이전 실행·평가 또는 steering의 lineage |
| S04 정책과 교환 | `manager_delegation` | 사용자 pin을 보존하며 허용된 팀·Profile·범위·예산에서 구성하는 책임 |
| S10 상태 관찰 | `alert_event` | 주의를 전달하는 제한된 사건 |
| S10 상태 관찰 | `health_report` | 선언한 건강 상태의 관찰 |
| S10 상태 관찰 | `snapshot_freshness` | 파생 조회의 원본 revision·시각·신선도·완전성 |

## 공통 관계 전체 목록

12개 관계는 모두 설명용이다. 각 관계의 허용 주체·대상 종류는 catalog의 `subject_kinds`와 `object_kinds`를 함께 확인한다. 관계가 있다는 사실만으로 권한이나 진실성을 만들지 않는다.

| 관계 식별자 | 연결하는 뜻 |
|---|---|
| `instanceOf` | 객체가 어떤 계약 종류를 구체화했는지 설명 |
| `ownedBy` | 자원이나 상태에 책임을 지는 Operation을 설명 |
| `defines` | 발행자와 용어·계약 정의를 연결 |
| `uses` | 실행·요청과 정확한 해석 pin을 연결 |
| `derivedFrom` | 관찰과 출처 근거를 연결 |
| `respondsTo` | 응답과 허용된 요청의 상관관계를 연결 |
| `targets` | 인간 행동과 정확한 소유자 대상·revision을 연결 |
| `projectionOf` | 읽기 전용 snapshot과 소유자 원본 상태를 연결 |
| `evaluates` | 평가와 명시적인 수용 기준을 연결 |
| `adoptedBy` | 변경 불가능한 능력 배포본과 소비자의 채택 lock을 연결 |
| `publishedFrom` | 능력 배포본과 후보·검토 근거를 연결 |
| `continues` | 이전 불변 segment와 수락된 후속 segment를 연결 |

## 그룹별 파이프라인과 적용 한계

| 목적 | 파이프라인 | 적용 한계와 보강할 부분 |
|---|---|---|
| 정체성 | manifest 선언 → 신뢰한 인증 → 소유자 확인 | 선언된 소속으로 인증이나 접근 권한을 대체하지 않는다. 실제 identity adapter는 Operation이 채택한다. |
| 의미 식별과 pin | 정의 확인 → 정확한 버전·digest 선택 → 수신자 필수 의미 확인 | 현재 reference는 로컬 Core bundle을 해석한다. 여러 도메인 패키지의 내용 검증·로딩·협상은 별도 구현이다. |
| 자원과 증거 | 논리 참조 → 소유자 정책 → 허용된 근거 조회 | 참조는 경로 접근 권한이 아니다. 부분 조회에서 알 수 없는 내용은 unknown으로 남긴다. |
| 정책과 교환 | Gateway admission → 효과 의도 기록 → 실행·복구 결과 조정 | 읽기·공개·실행 권한을 구분한다. 실행 의도와 전달 receipt만으로 실행 성공을 확정하지 않는다. |
| 작업과 평가 | 목적 정의 → 실행 결과 → 소유자 기준 평가 | 작업 완료와 평가 수용을 구분한다. 도메인 품질은 Operation별 검증이 필요하다. |
| 인간 제어 | 대상·revision·해석 pin 고정 → 인간 응답 → 소유자 admission | 의미나 대상이 바뀌면 이전 승인을 재사용하지 않는다. |
| 경험과 검토 | 제한된 후보 → 별도 주장 → 범위가 정해진 검토 → 승격 판단 | 현재 assertion 계약은 Experience 출처를 요구한다. 일반 도메인 주장 전체의 저장 계약으로 사용하지 않는다. |
| 배포와 채택 | 검토 근거 → 정확한 배포본 → 소비자 채택 lock | 공개·전달·채택·실행은 서로 다른 단계다. 도메인 온톨로지 패키지 발행은 후속 구현이다. |
| Graph 실행 | 명시적 배정 → 해석과 능력 고정 → 실행 계획 → checkpoint | 의미 유사도로 도구나 executor를 자동 허용하지 않는다. Graph-less Operation도 유효하다. |
| 상태 관찰 | 소유자 원본 → 제한된 snapshot·alert → 읽기 전용 표시 | 관찰 화면은 실행 상태의 소유자가 아니다. 신선도와 완전성을 함께 확인한다. |

## Operation에서 작성하기

[온톨로지 README 초안](../templates/ontology.README.md.in)과 [AGENTS 초안](../templates/ontology.AGENTS.md.in)을 Operation의 `Ontology/`에 맞게 사용한다. 유지하는 정의는 Operation 내부에 두고, 기존 정의 원본을 먼저 선언한다. 지속적인 주장·검토·채택 기록은 Operation 소유 State에, 도메인 증거와 지식은 기존 Vault에 둔다. 진행 상태는 Operation 루트의 `PROJECT_STATE.md`에 기록한다.

공통 의미는 **catalog → 생성 표현 → 정합성 확인 → Core release → 정확한 참조**로 관리한다. 도메인 의미는 **기존 원본 확인 → 용어·관계 작성 → 소유자 검토 → 해당 계약 반영 또는 후속 패키지 채택 준비**로 작성한다. 정렬은 **실제 불일치 확인 → 목적·방향을 정한 제안 → 참여자 검토 → 필요한 변환 검증 → 정확한 버전 고정과 수신자 채택** 순서로 구체화한다.

RDF·OWL·SHACL, 그래프 저장소, 추론 서비스, 온톨로지 MCP, 도메인 패키지 로더와 실제 정렬 실행은 이 구조의 구성 요소로 요구하지 않는다. 작성 공간과 공통 표현을 갖추었다는 사실은 운영 채택이나 품질 향상의 증거가 아니다.
