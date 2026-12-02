# 남은 확인과 아직 만들지 않은 기능

현재 남은 일은 기능 자체의 설명과 분리해 이곳에 모읍니다. **구현되어 있지만 실제 사용을 더 봐야 하는 일**과 **아직 구현하지 않은 모바일 요청 기능**은 다릅니다. 완료 근거는 [[status]]에서 확인할 수 있습니다.

## 다음에 이어갈 일

현재 인계 기록은 다음과 같습니다.

{{state:handoff}}

위 인계 기록은 보류된 이슈 #12(장시간 Activity heartbeat, 배터리 절전 중 예약 작업 미루기)를 계속할지 소유자와 정하는 일을 가리킵니다. 이슈 #12의 운영 Mac 검증은 끝났고, 그 결과 시계 문제는 이슈 #14로 해결됐습니다([[E_ISSUE14_OVERNIGHT]]). 남은 두 항목은 실행 도중 실제로 잠드는 경우를 줄이려는 것인데, 지금은 그런 경우도 결과를 쓰지 않은 실패로 정리됩니다. Owner 재시작과 실제 State 변경은 소유자 승인을 받은 뒤에만 합니다. 이전 모바일 후속은 끝났습니다. 소유자가 세 단축어·캡처 receiver·폰 설정을 iPhone에 전달해 가져왔고 캡처와 Pull·Push를 실제로 쓰고 있다고 보고했습니다([[E_THREE_SHORTCUT_DELIVERY]], [[E_THREE_SHORTCUT_PHONE_RUNTIME]]). 신규·삭제 파일, 변경 없음 push, 취소 같은 경계 사례는 따로 기록하지 않았습니다([[E_THREE_SHORTCUT_PHONE_EDGE_CASES]]). 이와 별개로 두 갈래 후속 경계가 남아 있습니다.

- **위키 갱신 흐름과 별도 서버 운영 배포:** 일회용 로컬 미리보기 브라우저 확인은 통과했습니다([[E_CORE_0211_WIKI_BROWSER]]). Operation 변경은 `Operations/KnowledgeOS`, 위키 변경은 `Sites/knowledgeos` 작업 브랜치에서 세부 worktree(`Tmp/worktrees/wt/<작업 브랜치>/<작업>/`)로 진행합니다. 위키는 Operation 변경이 스트림 `dev/knowledgeos`에 병합된 뒤 `make -C Sites build OPERATION=knowledgeos`·`make -C Sites check OPERATION=knowledgeos`로 갱신·검증하고, `dev/knowledgeos`에서 `main`으로 향하는 PR로 통합합니다. 향후 다른 사용 화면을 추가할 때도 전역 홈페이지에서 KnowledgeOS 홈페이지를 거쳐 각 구현된 화면으로 들어가는 탐색 구조를 유지합니다. 이 개발 Mac이 아닌 비공개 tailnet 연결 별도 서버 컴퓨터의 운영 정적 위키 배포(Tailscale Serve 포함)는 PR 병합과 별개의 명시적 소유자 승인으로 진행합니다([[E_CORE_0211_LIVE_REMOTE_WIKI]]).
- **이번 채택 범위 밖의 미실행(`not_run`) 운영·외부 항목:** 현재 소스는 `config/core-adoption.json`에 고정된 Core 릴리스를 따르며(라이브 Runtime·State 미활성화, 현재 Runtime 표준 경로는 `Runtimes/knowledgeos-runtime/`이며 다음 소유자 승인 활성화 시 재구성), 과거 Core `0.21.1` 채택 당시 `Runtimes/knowledgeos/.venv` 고정 설치와 `States/Operations/knowledgeos/` 수동 호환성 채택(과거 98개 Work·10개 과거 admitted 바인딩·미해결 3개 unknown·Core `0.20.1` Experience 후보 4개 보존)을 확인했고 Owner는 여전히 중지 상태입니다([[E_CORE_0211_LIVE_BACKUP]], [[E_CORE_0211_LIVE_RUNTIME]], [[E_CORE_0211_LIVE_STATE]], [[E_CORE_0211_LIVE_VERIFY]]). 기존 온디맨드 중지 정책과 C7 예약 정책은 그대로 유지되며, 추후 사용자가 Thin Client 등으로 Owner를 정상 기동하면 놓친 예약 슬롯·복구·알림이 실행될 수 있습니다. 실제 Owner 기동([[E_CORE_0211_LIVE_ACTIVATION]]), 외부 모델·Discord·`HermesTrace` 연동([[E_CORE_0211_LIVE_EXTERNAL]])과 Obsidian GUI·물리 기기 확인([[E_CORE_0211_LIVE_DEVICE]])은 새로운 차단 조건이 아니라 비활성 채택 범위 밖의 미실행(`not_run`) 항목입니다.

라이브 KnowledgeOS를 다시 가동한 뒤에 이어서 확인할 중지 이전 실사용 항목은 세 가지입니다.

1. **Home·Tasks 화면 확인.** 데일리의 기한 없는 할 일이 실제 Obsidian 보기에서 나타나고, 과거 노트의 `[>]` 이월 항목은 숨겨지는지 확인합니다. 파일 처리와 Discord 전달은 실행 기록이 있고 새로 정리한 Tasks·Weekly Review는 Mac에서 질의 오류 없이 렌더한 기록이 있지만([[E_DASHBOARDS_MAC_RENDER]]), 위 두 조건을 짚은 장치 관찰은 남아 있습니다([[E_HOME_TASKS_DEVICE]], [[c12]]).
2. **열린 정리 제안의 사용자 검토.** 제안을 적용할지 거절할지는 사용자가 결정합니다. 에이전트가 문서를 정비한다는 이유로 대신 결정하지 않습니다([[c6]]).
3. **관련 노트·선택 질문 문턱 조정.** `related_min_score`, `related_min_probability`, `min_confidence`를 실제 노트 결과와 비교합니다. 각각 벡터 후보 문턱, 관련성 판단 확률 문턱, 선택형 답의 채택 문턱입니다([[c3]], [[c2]]).

## `config/core-adoption.json`에 고정된 Core 릴리스 정렬 및 과거 Core 0.21.1 호스트 채택 이력 (Owner 중지 유지)

- **현재 소스 고정값 정렬:** [core-adoption.json](config/core-adoption.json)에 고정된 Core 릴리스를 따르며, 라이브 호스트 Runtime·State 재활성화는 포함하지 않습니다([PROJECT_STATE.md](PROJECT_STATE.md)).
- **과거 Core `0.21.1` 소스·위키 정렬 이력:** 당시 `InterOps`(`/interops/*`)의 발신자별 HMAC 인증·카탈로그 기반 `gateway` 전용 접수 우회 차단·신선도·`ResourceReference` 경계 보완, 원장 정산, 고정 컨테이너 추적·린트·집중 테스트, `Sites` `knowledgeos` 네임스페이스 빌드·검사, 일회용 로컬 미리보기 브라우저 확인을 통과했습니다([[E_CORE_0211_STATIC]], [[E_CORE_0211_RUNTIME]], [[E_CORE_0211_WIKI_ARTIFACT]], [[E_CORE_0211_WIKI_BROWSER]]).
- **과거 Core `0.21.1` 호스트 Runtime 고정 설치 및 수동 State 호환성 채택 이력:** `0o700`/`0o600` 복구 백업(778개 파일 복원 검증)을 만든 뒤 당시 `Runtimes/knowledgeos/.venv`에 `uv sync --frozen --no-dev`로 로컬 `knowledgeos`·`operationkit` 편집 가능 패키지만 설치했고(기존 서드파티 45개 불변), 실제 `States/Operations/knowledgeos/` 778개 파일을 고쳐 쓰지 않고도 복원 사본에서 98개 Work 컴파일 호환성과 0건의 JSON 오류/미결 인텐트를 확인했습니다([[E_CORE_0211_LIVE_BACKUP]], [[E_CORE_0211_LIVE_RUNTIME]], [[E_CORE_0211_LIVE_STATE]], [[E_CORE_0211_LIVE_VERIFY]]).
- **분리된 미실행 후속 범위:** 비공개 tailnet 연결 별도 서버 컴퓨터의 운영 정적 위키 배포, C7 놓친 예약 슬롯 정책을 포함한 Owner 기동, 외부 모델·Discord·`HermesTrace` 활성화, Obsidian GUI·물리 기기 확인은 이 채택과 분리된 미실행 후속 범위입니다.

## 별도 실행 근거가 필요한 경로

먼저 **공유 System One의 선택지 배열 전달**을 바로잡을 필요가 있습니다. 내부 도구는 선택지 목록을 받지만 Hermes→Owner의 HTTP 검사는 현재 배열을 거절합니다. 문자열·객체·정수와 구별해 배열을 검사하고, 실제 도구 HTTP 경계를 지나는 검증을 추가하는 것이 다음 구현 범위입니다. 이번에는 소스 대조만 했고 동작은 바꾸지 않았습니다([[status]]).

공개 인터페이스 테스트가 있어도 다음 실환경 근거까지 생긴 것은 아닙니다.

| 확인할 경로 | 지금 구별해야 할 한계 |
|---|---|
| 공유 System One 도구를 쓰는 네 모델 팀원 | 도구 설치·집중 테스트는 있으나 `linker`·`connector`·`challenger`·`synthesizer`의 새 실제 모델 호출은 미실행([[E_SHARED_SYSTEM_ONE_MODELS]]) |
| 기본 다섯 작업의 자연 실행과 지속 사용 | 임시 예약 슬롯·수동 실행·따라잡기 기록이 모든 기본 시각의 장기 관찰은 아님 |
| 문서 관리의 상태·보관 제안 | 실제 System One 상태 제안과 실제 Bases 사용 관찰은 별도 |
| 제안 거절·낡은 제안·자동 변경 되돌리기 | 실제 제안 적용 기록이 이 분기들까지 증명하지 않음 |
| Gateway의 다른 Operation과의 왕복 | 구현·테스트와 실제 송신자/수신자 연동은 별개 |
| HermesTrace 수신기 | 로컬 사건·Candidate 생성과 실제 수신 확인은 별개 |
| 충돌·효과 결과 불명의 즉시 Discord 전달 | 요약·데일리 메시지 전달이 즉시 경고 조건의 실행 근거는 아님 |
| 실제 Owner의 관리 콘솔 | 기존 브라우저 관찰은 일회용 합성 환경 |

과거 Gemma 분류의 시간 초과나 사이드바 1.1.0의 팝업 미확인은 당시 구성의 이력입니다. 현재 분류기는 Terra high이고, 사이드바는 인라인 방식입니다. 과거 구성을 다시 검증하는 일을 현재 과제로 만들지 않습니다.

## 실제 사용으로 정할 세 가지

Blueprint §9에 남아 있는 열린 질문입니다.

- **검색 품질:** 기본 관련성 점수와 이웃 수가 실제 노트에서 적절한가.
- **예약 주기:** 지금의 다섯 작업 시각·주기가 실제 사용에 맞는가.
- **보기 도구:** 문서 관리에 Obsidian 코어 Bases만으로 충분한가.

이는 기능이 없다는 뜻이 아니라 기본값과 도구 선택의 적합성을 평가하는 일입니다. [Blueprint의 열린 질문](OBSIDIAN_VAULT_BLUEPRINT.md#9-open-questions-and-follow-ups)이 원본입니다.

## 모바일: 구현된 흐름과 예약된 후속

현재 모바일에서는 Obsidian으로 노트를 쓰고 Working Copy로 동기화합니다. M1의 템플릿과 `KOS 캡처`·`KOS Pull`·`KOS Push` 세 단축어는 구현과 로컬 서명 파일 준비가 되어 있으며, 실제 iPhone·iPad 가져오기와 동작 확인은 별도입니다([[usage]]). Mac이 동기화된 파일을 받은 뒤 기존 예약 작업이 처리하는 흐름과 달리, **모바일 요청 표시로 KnowledgeOS를 호출하는 M2와 GitHub Actions M3는 아직 예약 상태**입니다.

| 항목 | 현재 범위 | 남은 확인·결정 |
|---|---|---|
| M1 템플릿·캡처·동기화 단축어 | 표준 노트 생성, 메모·선택 URL 캡처, Working Copy Pull·Push를 위한 세 단축어 구현·로컬 서명 파일 준비 | 파일 전달 뒤 실제 기기에서 가져오기·캡처·Pull·Push 확인; 구현·검증 범위는 [[usage]]와 [[status]] 참조 |
| 폰 화면 구성 | 속성 아래 Note Toolbar, Notebook Navigator·Style Settings, 대시보드 밀도 설정 | Obsidian 강제 종료 후 툴바 갱신, 플러그인 로드·서랍 탭, 대시보드 렌더, Tasks의 JavaScript 질의 설정 확인([[E_PHONE_NAVIGATOR_DEVICE]], [[E_DASHBOARDS_PHONE_DEVICE]]) |
| M2 Vault를 통한 요청 | `kos_request` 또는 `00_Inbox/Requests/`를 Mac이 읽어 접수 | 기기 간 요청 신원, 중복 방지, 결과 알림 |
| M3 GitHub Actions | push된 노트의 YAML·충돌·중복 ID를 결정적으로 검사 | 결과 전달 방식; Git 작성자를 늘릴 경우 계약 개정 |

M2의 속성과 폴더는 예약만 되어 있습니다. 지금 노트에 표시를 적는다고 요청이 실행되지는 않습니다. 모바일 전용 KnowledgeOS 앱, 원격 관리 API 개방, Actions의 모델 호출이나 자격 증명 보관을 이 계획에 포함하지 않습니다.

원본 범위는 [기능 명세의 모바일 후속](docs/CAPABILITIES.md#follow-up-mobile)과 [사용자 모바일 흐름](USER_FEATURE_SPEC.md#모바일)에서 확인할 수 있습니다.

## 막힘 기록

아래는 PROJECT_STATE의 blocker 기록입니다. 해결된 행은 과거 장애가 해소되었음을 뜻하며 현재 작업을 막는 것으로 읽지 않습니다.

{{state:blockers}}
