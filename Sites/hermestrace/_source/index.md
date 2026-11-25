# HermesTrace 개요

HermesTrace(`hermestrace`)는 여러 Operation의 **경험(Experience)**을 모아 검토하고, 함께 쓸 만한 것을 승격하는 역할을 맡을 foundation Operation입니다. Operation은 AgentFabric 안에서 자기 목적과 권한, 저장소를 가진 단위입니다.

> [!status] 계획 단계
> HermesTrace에는 코드, 실행 환경, 수신 서비스, 저장된 State가 없습니다. 이 위키의 동작 설명은 Core 계약이 정해 둔 것과 앞으로 구현할 계획이며, 실행해 확인한 기능이 아닙니다.

## 왜 중심에 있나요

각 Operation은 실패, 시간 초과, 사람의 교정, 정책 거부 같은 사건을 자기 작업 안에서 겪습니다. 한 곳의 관찰이 다른 곳에도 도움이 되려면 세 가지가 지켜져야 합니다.

1. **원본은 넘기지 않습니다.** 보내는 쪽은 로그나 본문 대신 출처 참조와 짧게 줄인 관찰만 보냅니다.
2. **받았다고 믿지 않습니다.** 접수, 검토, 승격, 채택은 각각 별도의 결정입니다.
3. **채택은 받는 쪽이 정합니다.** 승격된 결과라도 쓰려는 Operation이 정확한 버전을 직접 골라야 적용됩니다.

Core 계약은 이 가운데 검토와 승격의 담당자로 HermesTrace를 지정합니다. 그래서 HermesTrace가 없는 지금은 보내는 쪽 준비가 있어도 경험이 다른 Operation으로 퍼지는 경로가 완성되지 않습니다.

## 한눈에 보는 흐름

```
보내는 Operation        HermesTrace (계획)           받아 쓰는 Operation
---------------        ------------------           -------------------
사건 기록
  → 후보 추출
  → outbox 보관  ──제출──→ 접수·저장
                 ←─영수증──
                          검토 → 승격  ──────────→  채택 여부 결정
                                                    → 정확한 버전 고정
```

단계별 의미는 [[lifecycle]]에, 누가 무엇을 소유하는지는 [[boundaries]]에, 지금의 상태는 [[status]]에 있습니다.

## 근거 문서

이 위키가 공개 근거로 연결하는 파일은 아래 세 개입니다. 사람이 읽는 안내는 [README.md](README.md), 소유권과 작업 지침은 [AGENTS.md](AGENTS.md), 진행과 증거는 [PROJECT_STATE.md](PROJECT_STATE.md)가 담당합니다. 경험 관련 record의 정의는 저장소의 `Core/contracts/catalog.json`과 `Core/docs/`가 소유합니다.

{{sources}}
