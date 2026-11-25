# 읽는 사이트와 권한이 있는 실행은 다릅니다

이 페이지를 읽어도 후보를 제출하거나 State를 바꿀 수 없습니다. Sites는 공개 대상으로 명시한 설명과 코드 사본만 제공합니다. 실제 수신·접수 권한은 HermesTrace에 있습니다.

## 정본과 사본

| 대상 | 역할 | Sites에 포함되나요? |
|---|---|---|
| Operation 소스 | 동작을 구현한 코드 | 목록에서 고른 파일의 텍스트 사본만 |
| HermesTrace 소유 State | 후보·영수증의 정본 | 아니요 |
| HermesTraceHub Inbox | State에서 다시 만드는 Markdown 뷰 | 아니요 |
| 연결 비밀·소켓 | 실행 인증과 전달 | 아니요 |

수신기 State에는 비공개 디렉터리·파일 권한과 심볼릭 링크 제한이 있습니다. 읽기용 Inbox는 정본이 아니며 그 노트를 수정하는 것으로 접수 사실이 바뀌지 않습니다. 근거는 [수신기](src/hermestrace/operating.py)에 있습니다.

## 여러 수신 코드의 범위를 섞지 않습니다

[로컬 서버 진입점](src/hermestrace/local_server.py)과 [Inbox 모듈](src/hermestrace/inbox.py)도 별도로 있습니다. 이 위키의 상세 처리 순서는 현재 KnowledgeOS 경험 제출과 연결되는 `operating.py` 경로를 기준으로 합니다. 서로 다른 진입점의 기능을 합쳐 이미 통합 운영되는 백엔드처럼 설명하지 않습니다.

## 외부에서 읽는 방법

Sites는 ExOps의 정적 내보내기 경계를 통해 로컬에서 제공하고, 서버의 Tailscale Serve로 비공개 tailnet에 연결할 수 있습니다. 이는 문서를 읽는 경로입니다. 일반 인터넷 공개, Funnel, HermesTrace 수신기 원격 활성화는 포함하지 않습니다.
