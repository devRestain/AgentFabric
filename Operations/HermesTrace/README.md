# HermesTrace

HermesTrace는 AgentFabric의 foundation Operation으로, 다른 Operation이 보낸 **경험(Experience)** 후보를 받아 보관하고, 검토하고, 공유할 만한 것을 승격하는 역할을 맡는다. 지금은 **계획 단계**다. 코드, 테스트, 실행 환경, 수신 서비스, 저장된 State가 없으며 아래 설명은 모두 구현해야 할 역할이다.

## 왜 필요한가

각 Operation은 자기 작업에서 실패, 사람의 교정, 정책 거부 같은 사건을 겪는다. 이 관찰을 다른 Operation도 활용하려면 원본을 넘겨주지 않으면서 출처가 분명한 형태로 모으고, 검토를 거쳐야 한다. HermesTrace는 그 접수·검토·승격을 한곳에서 책임진다. 각 Operation의 원본 기록과 채택 결정은 그 Operation에 그대로 남는다.

## 계획한 흐름

| 순서 | 단계 | 담당 |
|---|---|---|
| 1 | 원본 참조와 사건 기록, 최소화한 후보 추출, 전송 대기열(outbox) | 보내는 Operation |
| 2 | InterOps `experience_submission` 제출 | 보내는 Operation |
| 3 | 후보와 접수 영수증을 함께 저장한 뒤 응답 | HermesTrace |
| 4 | 범위가 정해진 검토와 승격 판단 | HermesTrace |
| 5 | 승격된 능력의 채택과 정확한 버전 고정 | 받아 쓰는 Operation |

**전달, 검토, 승격, 채택은 서로 다른 단계다.** 접수 영수증은 후보가 저장되었다는 뜻일 뿐, 내용이 사실이거나 교훈으로 인정되었다는 뜻이 아니다.

`HermesTraceHub` Inbox Markdown은 사람이 접수 목록을 읽기 위한 화면이다. HermesTrace State에서 언제든 다시 만들 수 있으며, 접수 여부를 판정하는 기준이 아니다.

## 지금 할 수 있는 것

실행할 수 있는 명령이나 접속할 화면은 없다. KnowledgeOS에는 보내는 쪽 구현(C9)이 있지만 실제 HermesTrace와의 연동은 확인된 적이 없다. 설명 페이지는 monorepo `Sites/`의 `/hermestrace/`와 `/hermestrace/wiki/`이며, wiki 원고는 `Sites/hermestrace/_source/`에서 작성한다. 알림 bot, 제어 화면, ExOps 노출 방식은 아직 선택하지 않았다.

## 구조와 소유권

Operation ID는 `hermestrace`다. 구현이 시작되면 canonical State는 `States/Operations/hermestrace/`, 재생성 가능한 Runtime은 `Runtimes/hermestrace-runtime/`에 둔다. 접수한 후보 사본, 접수 영수증, 검토·승격 기록, Inbox 화면은 HermesTrace가 소유한다. 보내는 Operation의 원본 기록·증거·outbox와 받아 쓰는 Operation의 채택 lock은 HermesTrace가 읽거나 고치는 대상이 아니다.

foundation Operation이라는 분류는 역할을 설명할 뿐 어떤 권한도 주지 않는다.

## 문서

- 작업 지침: [AGENTS.md](AGENTS.md)
- 진행·계획·증거의 유일한 원장: [PROJECT_STATE.md](PROJECT_STATE.md)
- 정확한 Core pin: [config/core-adoption.json](config/core-adoption.json)
- Core 계약: [작성 지침](../../Core/docs/OPERATION_AUTHORING.md), [공통 포트](../../Core/docs/COMMON_PORTS.md), [계약 catalog](../../Core/contracts/catalog.json)
