# 소유와 경계

HermesTrace가 맡을 것과 맡지 않을 것을 정리합니다. 아래 책임은 계획이며, 지금 HermesTrace가 보관 중인 데이터는 없습니다.

## 누가 무엇을 소유하나

| 대상 | 소유자 | HermesTrace가 하지 않는 일 |
|---|---|---|
| 원본 기록, 사건, 증거 파일 | 보내는 Operation | 상대의 State나 Vault를 직접 읽기 |
| 후보 원본, outbox, 재전송 | 보내는 Operation | 재전송 대신 결정하기 |
| 접수한 후보 사본과 접수 영수증 | HermesTrace | 저장 전에 접수했다고 응답하기 |
| 검토 기록과 승격·철회 기록 | HermesTrace | 접수를 검토 완료로 취급하기 |
| `HermesTraceHub` Inbox Markdown | HermesTrace | 이 화면을 접수 판정의 기준으로 삼기 |
| 채택 결정과 버전 고정 | 받아 쓰는 Operation | 상대의 설정·State 고치기 |
| record와 규칙의 정의 | Core | Core에 없는 record나 필드 만들기 |

## State가 원본이고 Inbox는 화면입니다

`HermesTraceHub` Inbox Markdown은 사람이 접수 목록을 읽기 쉽게 만든 표현입니다. 이 파일을 고치거나 지워도 접수 기록이 바뀌어서는 안 되며, HermesTrace State에서 다시 만들 수 있어야 합니다. 접수되었는지는 State의 후보와 영수증으로만 판단합니다.

계획한 저장 위치는 `States/Operations/hermestrace/`이고, 재생성할 수 있는 Runtime은 `Runtimes/hermestrace-runtime/`입니다. 둘 다 machine이 소유하며 Git에 넣지 않습니다.

## foundation 역할은 권한이 아닙니다

Core는 `hermestrace`를 foundation Operation identity로 정해 두었습니다. 이는 어디로 보내면 되는지를 설명하는 분류입니다. 이 분류만으로 HermesTrace에 보낼 권한, 다른 Operation에 요청할 권한, 자료를 읽을 권한이 생기지 않습니다. 보내는 쪽의 명시적인 허가와 받는 쪽의 승인이 따로 필요합니다.

사람은 HermesTrace를 거치지 않고도 각 Operation에 직접 요청할 수 있습니다.

## 이 사이트의 경계

이 위키는 정적 설명입니다. 후보 목록, 접수 상태, 검토 버튼을 제공하지 않으며 어떤 State에도 접근하지 않습니다. 실제 화면은 구현되고 연결된 뒤에만 추가합니다.

흐름 전체는 [[lifecycle]]에, 근거 문서는 [README.md](README.md)와 [AGENTS.md](AGENTS.md)에 있습니다.
