# 경험의 흐름

경험 하나가 만들어져 다른 Operation에서 쓰이기까지의 단계입니다.

> [!status] 읽는 법
> record 이름과 규칙은 **Core 계약이 정의한 것**입니다. HermesTrace가 맡는 접수·검토·승격은 **아직 구현하지 않은 계획**입니다. KnowledgeOS에는 보내는 쪽 구현(C9)이 있지만, 실제 HermesTrace와 주고받은 기록은 없습니다.

## 단계별 record

| 순서 | record | 쉬운 뜻 | 담당 | HermesTrace 구현 |
|---|---|---|---|---|
| 1 | `ExperienceSourceReference` | 어느 기록의 어느 판을 보고 말하는지 가리키는 참조 | 보내는 Operation | 해당 없음 |
| 2 | `ExperienceSourceEvent` | 소유자가 먼저 저장해 두는 제한된 사건 관찰 | 보내는 Operation | 해당 없음 |
| 3 | `ExperienceCandidate` | 외부로 보낼 수 있게 줄인 후보 | 보내는 Operation | 해당 없음 |
| 4 | `ExperienceOutboxEntry` | 보낼 일과 재시도 상태를 남기는 대기열 항목 | 보내는 Operation | 해당 없음 |
| 5 | `InterOpsEnvelope` | Operation 사이를 건너는 제출 봉투 | 보내는 Operation | 받는 쪽 확인이 계획 |
| 6 | `ExperienceDeliveryReceipt` | 접수했는지 거절했는지 알려 주는 영수증 | HermesTrace | 계획 |
| 7 | `SemanticAssertion`, `SemanticAssertionReview` | 후보에서 뽑은 별도의 주장과 그 검토 | HermesTrace | 계획 |
| 8 | `CapabilityRelease`, `CapabilityPromotionReceipt` | 공유할 능력의 발행과 철회 | HermesTrace의 승격 판단 | 계획 |
| 9 | `CapabilityAdoptionLock`, `CapabilityLock` | 쓰기로 한 정확한 버전의 고정 | 받아 쓰는 Operation | 해당 없음 |

## 보내기 전: 줄이고 저장하기

보내는 Operation은 후보를 뽑기 **전에** 사건과 원본 참조를 자기 저장소에 남깁니다. 참조는 소유자, 기록 종류, ID, 판(revision), 내용 digest로 정확한 원본을 가리킵니다. 증거는 `ArtifactReference`라는 제한된 포인터로만 표시하며, 포인터를 받았다고 파일을 읽을 권한이 생기지는 않습니다.

후보에는 원본 로그나 자유 본문을 담지 않습니다. 요약은 512자 이하, 증거 참조는 8개 이하, 후보 전체는 4096바이트 이하이며, 보낼 수 있는 분류는 `public`과 `internal`뿐입니다. 일상 진행(`routine_progress`) 사건은 후보가 될 수 없습니다.

## 제출과 접수

제출은 InterOps의 `standard_submission`이고, 목적은 `experience_submission`, 내용 종류는 `experience.candidate`입니다. 보내는 쪽의 export 허가와 별개로 받는 쪽도 자기 정책으로 받을지 판단합니다.

HermesTrace가 지켜야 할 접수 규칙은 다음과 같습니다(계획).

- 후보와 그에 대응하는 영수증을 **함께 저장한 뒤에** 응답합니다.
- 같은 key와 같은 내용이 다시 오면 같은 영수증을 돌려줍니다.
- 같은 key인데 내용이 달라졌으면 충돌로 처리합니다.
- 응답을 못 받은 쪽은 다시 보내기 전에 접수 여부를 먼저 조회합니다.
- 자리가 없으면 검토 전 후보를 지우지 않고 새 접수를 거절합니다.

영수증의 `disposition`은 `admitted`(접수) 또는 `rejected`(거절)입니다. `admission_level`이 `owner_durable`이면 받는 쪽 State에 저장되었다는 뜻이며, 검토나 승격을 뜻하지 않습니다.

## 검토와 승격 (계획)

접수한 후보는 사실도 교훈도 아닙니다. 계획한 순서는 **후보 → 별도의 주장 → 범위가 정해진 검토 → 승격 판단**입니다. 검토는 `supported`, `rejected`, `insufficient_evidence`, `withdrawn` 가운데 하나를 덧붙여 기록하며, 철회해도 이전 기록을 지우지 않습니다.

승격은 `CapabilityRelease`로 발행하거나 철회하는 일입니다. 현재 Core의 `CapabilityPromotionReceipt`는 `hermestrace_fixture`라는 **로컬 모의 권한만** 허용하며 어떤 실제 권한도 주지 않습니다. HermesTrace가 진짜로 승격하려면 새 Core release에서 실제 권한 값을 먼저 정해야 합니다.

## 채택

승격된 능력이 자동으로 설치되지는 않습니다. 쓰려는 Operation이 사람의 승인 절차를 거쳐 자기 `CapabilityAdoptionLock`을 남기고, 실행할 때 `CapabilityLock`으로 정확한 버전과 digest를 고정합니다. HermesTrace는 다른 Operation의 설정이나 State를 바꾸지 않습니다.

책임의 경계는 [[boundaries]]에서 이어서 읽습니다. 작업 지침 원문은 [AGENTS.md](AGENTS.md)입니다.
