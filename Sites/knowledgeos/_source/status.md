# 현재 확인된 범위

기능 페이지는 현재 소스가 어떻게 동작하는지를 설명합니다. 이 페이지는 **그 동작을 실제로 어디까지 실행해 보았는지**를 따로 보여 줍니다. 근거는 [PROJECT_STATE.md](PROJECT_STATE.md)에 기록된 관찰입니다. 이번 위키 집필에서는 KnowledgeOS 작업이나 Vault 변경을 새로 실행하지 않았습니다.

이 페이지는 별도의 상태 원장이 아닙니다. `Core/docs/OPERATION_STATE.md` 규칙에 따라 Operation 루트의 [PROJECT_STATE.md](PROJECT_STATE.md)가 유일한 작성 대상 작업 조정 원장이며, 아래 기계 기록은 그 판에서 생성한 읽기용 뷰이고 수동 본문은 그 범위를 설명합니다. 하단 digest는 생성 근거의 판을 식별할 뿐 현재 실행 상태가 아닙니다. 실시간 관찰 시각·서비스 상태는 이 정적 페이지에서 수집하지 않습니다.

## 과거 Core 채택 시점의 중지 관찰과 현재 소스 고정값

- **Owner 중지는 과거 Core 채택 당시의 관찰입니다**: 당시 KnowledgeOS Owner(`127.0.0.1:8765`, LaunchAgent `com.agentfabric.knowledgeos.owner`)를 기동하지 않은 비활성 검증 범위가 [PROJECT_STATE.md](PROJECT_STATE.md)에 남아 있습니다([[E_CORE_0211_LIVE_VERIFY]]). 이는 지금 운영 Mac의 Owner가 중지 중이거나 실행 중이라는 근거가 아닙니다. 이번 위키 작업에서는 라이브 상태를 조회하거나 변경하지 않았습니다. 온디맨드 시작·중지 정책과 C7 예약의 구현은 [[architecture]]와 [README](README.md)에서 설명합니다.
- **`config/core-adoption.json`에 고정된 Core 릴리스와 과거 Core `0.21.1` 호스트 Runtime·수동 State 호환성 채택 이력**:
  - **현재 소스·위키 정렬**: [core-adoption.json](config/core-adoption.json), [core_records.py](src/knowledgeos/core_records.py), [interops.py](src/knowledgeos/interops.py), [c10_gateway.py](src/knowledgeos/capabilities/c10_gateway.py), [exops.py](src/knowledgeos/exops.py)는 `config/core-adoption.json`에 고정된 Core 릴리스에 정렬됩니다(라이브 Runtime·State 재활성화 없음, 현재 Runtime 표준 경로는 `Runtimes/knowledgeos-runtime/`이며 다음 소유자 승인 활성화 시 재구성). 과거 Core `0.21.1` 정렬 당시 고정 개발 컨테이너의 추적·린트·집중 테스트·의미 검증·`Sites` 게시 검사(`make -C Sites check OPERATION=knowledgeos`)([[E_CORE_0211_STATIC]], [[E_CORE_0211_SEMANTIC]], [[E_CORE_0211_RUNTIME]], [[E_CORE_0211_WIKI_ARTIFACT]]) 및 일회용 Mac loopback 미리보기(`127.0.0.1:8766`) 브라우저 확인([[E_CORE_0211_WIKI_BROWSER]])을 통과했습니다.
  - **과거 Core `0.21.1` 호스트 Runtime 고정 설치와 복구용 백업**: 당시 `0o700` 비공개 백업(`owner-state.tar.gz` 778개 파일 복원 해시·권한 100% 일치 포함)을 확보한 뒤([[E_CORE_0211_LIVE_BACKUP]]), 당시 `Runtimes/knowledgeos/.venv`에 격리된 `uv sync --frozen --no-dev`로 로컬 편집 가능 패키지 `knowledgeos==0.1.0`과 `operationkit==0.1.0`만 추가했습니다(기존 서드파티 45개 패키지 불변, `hatchling` 빌드 의존성은 격리 빌드 캐시로 보완, `.pth` 우회 미사용). 빈 `PYTHONPATH`와 LaunchAgent `PYTHONPATH` 모두에서 CLI `--help`·Core `0.21.1`·의미 번들 `0.7.1` 고정값·카탈로그(12 기능·9 역할·5 예약 작업)·Hermes profile 10개 드리프트 0건·`owner.json`/plist 무변경을 확인했습니다([[E_CORE_0211_LIVE_RUNTIME]]).
  - **State 형식 재작성 없는 수동 호환성 채택**: 별도 State 형식·전역 버전 마이그레이션 없이 복원 사본에서 JSON 전체 파싱 오류 0건, 미결 효과 인텐트 0건, 과거 98개 Work의 `compile_work` 호환성(과거 10개 admitted 바인딩·미해결 3개 unknown·Core `0.20.1`/`0.7.1` 대기 Experience 후보 4개 보존)을 확인했고 실제 `States/Operations/knowledgeos/` 778개 파일 해시는 수정 전후 100% 동일합니다([[E_CORE_0211_LIVE_STATE]]).
  - **비활성 정적·수동 범위 한정**: 이 검증은 비활성 설치 및 수동 호환성 확인(`installed_runtime_passive_compatibility_only_not_live_owner_activation`)이며 당시 Owner가 꺼져 있고 포트 `8765`가 닫혀 있으며 Temporal `knowledgeos` 네임스페이스 활성 워크플로가 0건임을 확인했습니다([[E_CORE_0211_LIVE_VERIFY]]). 추후 사용자가 Thin Client 등으로 Owner를 정상 기동하면 기존 C7 설정에 따라 놓친 예약 슬롯·복구·알림이 실행될 수 있으며, 해당 실제 Owner 기동([[E_CORE_0211_LIVE_ACTIVATION]]), 외부 모델·Ollama·Discord·HermesTrace 연동([[E_CORE_0211_LIVE_EXTERNAL]]), Obsidian GUI·물리 기기 확인([[E_CORE_0211_LIVE_DEVICE]]), 비공개 tailnet에 연결된 별도 서버 컴퓨터의 운영 정적 위키 배포([[E_CORE_0211_LIVE_REMOTE_WIKI]])는 이 비활성 채택 범위 밖의 미실행(`not_run`) 항목입니다(새로운 런타임 차단이 아님).
  - 아래 부록의 `E_REAL_*` 기록은 중지 이전 판의 보존된 과거 실행 관찰이며, 최신 상태는 [PROJECT_STATE.md](PROJECT_STATE.md) 원장에서 확인합니다.

위 `not_run` 구분은 Core 채택 당시의 검증 범위입니다. 이후 네이티브 대시보드 작업에서는 Mac의 Home·Mobile 전체·좁은 폭 렌더를 별도로 확인했습니다([[E_NATIVE_DASHBOARD_MAC]]). 이 관찰을 실제 iPhone 실행이나 Working Copy 적용 완료로 확대하지 않습니다([[E_NATIVE_DASHBOARD_DEVICE]]).

## 이슈 #11: 복구·알림의 소스 검증 범위

현재 소스에는 완료 commit 영수증 우선 정산, 실제 미해결 의도·효과 증거에 따른 결과 불명 정산, 상한 있는 잠금 대기, 절전 포함 시계와 서버 신원 검사, 부분 Vault·색인·발송 결과 보존이 구현되어 있습니다([[architecture]], [[c11]]). 종류·명령별 결과 불명 제목, 묶음 요약, 모든 참조 경로의 공개 정책, 마지막 발송 검사와 미시도 알림 몫 복원은 [[c5]], [[c8]], [[c12]]에서 설명합니다.

**이는 운영 반영이 아니라 소스 납품의 완료입니다.** 원장의 이슈 #11 목표·인수 기록은 아래 생성 뷰에서 읽을 수 있고, 격리 Temporal·스크립트 응답을 쓴 복구 테스트([[E_ISSUE11_RECOVERY_TESTS]]), C5/C8 테스트([[E_ISSUE11_NOTICE_TESTS]]), 최종 전체 테스트와 건너뛴 범위([[E_ISSUE11_FULL_TESTS]]), 인수 추적 검사([[E_ISSUE11_SPEC_TRACE]]), 린트·독립 소스 검토([[E_ISSUE11_LINT]], [[E_ISSUE11_SOURCE_REVIEW]])가 그 근거입니다. 최종 전체 테스트는 통과했지만 실제 Vault를 마운트하지 않았으므로 규격화 템플릿·Bases·모바일 `CaptureNote.js`의 해당 검사는 미확인으로 남습니다. 이 기록은 `static` 소스 검증 근거로 분류되어 있으며 운영 Mac 실행 관찰을 뜻하지 않습니다.

운영 Mac의 절전·복귀, 기존 결과 불명 21건의 사람 확인 정리, 새벽 예약 실행 관찰은 이슈 #11 범위에서 미실행입니다([[E_ISSUE11_LIVE_RUNTIME]]). Runtime 설치·Owner 재시작·Host·실제 Vault 변경([[E_ISSUE11_DEPLOYMENT]]), 실제 Hermes·모델 공급자·Ollama·Discord·HermesTrace 호출([[E_ISSUE11_EXTERNAL_SERVICES]]), Mac Obsidian·실물 iPhone 확인([[E_ISSUE11_DEVICES]])도 그 범위에서 하지 않았습니다. 모바일 전달·기기 검증의 차단은 이 소스 테스트가 아니라 이후 소유자의 iPhone 사용 보고로 해소되었습니다([[E_THREE_SHORTCUT_PHONE_RUNTIME]], [[roadmap]]).

## 이슈 #14: Temporal VM 시계 맞추기

이슈 #11 이후에도 Mac이 잠들었다 깬 직후의 예약 Work가 시간 초과로 실패했습니다. 원인은 Docker VM 안 Temporal 서버의 시계가 깨어난 직후 크게 늦어 있다가 나중에 한 번에 보정되는 데 있었습니다([[E_ISSUE14_BASELINE]]). 이제 Host 명령 `sync-clock`과 Owner의 Work 직전 맞추기가 구현되어 있습니다([[architecture]], [[SUR-11]]).

- **소스 검증**: Host 단위 테스트와 Operation 전체 테스트, 인수 추적 검사([[E_ISSUE14_TESTS]]).
- **운영 Mac 적용**: 설치된 Temporal 레시피를 새 Host 소스로 맞춘 뒤, 일부러 300초 늦춘 VM 시계를 Mac 시각으로 되돌렸습니다([[E_ISSUE14_LIVE_STEP]]). Owner를 다시 켠 뒤 첫 예약 Work 직전에 맞추기가 실행된 것도 로그로 확인했습니다([[E_ISSUE14_OWNER_ALIGNMENT]]).
- **하룻밤 운영 관찰**: Owner 재시작부터 다음 날 오전까지 예약 Work 39건이 Mac 절전 61회를 거쳤습니다. 모든 Work 시작 시점에 Mac과 Temporal 서버의 시계 차이는 1초 이하였고, 시계 지연 때문에 생긴 시간 초과와 새 결과 불명은 없었습니다. 그 사이 맞추기는 19번 실행됐고, 그중 수정 전이었다면 시간 초과로 이어졌을 604초·1936초 지연을 실제로 바로잡았습니다. 유일한 시간 초과 1건은 분류 단계가 시작된 직후 Mac이 실제로 잠든 경우였고, 결과를 쓰지 않은 실패로 정리됐습니다. 다음 날 같은 구간을 다시 분석해 39건이 모두 같게 재현되는 것도 확인했습니다([[E_ISSUE14_OVERNIGHT]]).
- **범위 밖**: 기존 결과 불명 21건의 사람 확인 정리, heartbeat, 배터리 절전 중 예약 작업 미루기.

## 모바일 사용성·단축어에서 확인한 범위

| 대상 | 확인한 것 | 아직 확인하지 않은 것 |
|---|---|---|
| 세 단축어(`KOS 캡처`·`KOS Pull`·`KOS Push`) | 내장 동작 admission과 donor 대조, Apple Anyone 서명, 로컬 배치([[E_THREE_SHORTCUT_NATIVE_ADMISSION]], [[E_THREE_SHORTCUT_SIGNING]], [[E_THREE_SHORTCUT_LOCAL_ASSETS]]), 소유자 보고에 따른 iPhone 전달·가져오기와 캡처·Pull·Push 실사용([[E_THREE_SHORTCUT_DELIVERY]], [[E_THREE_SHORTCUT_PHONE_RUNTIME]]) | 신규·미추적·삭제 파일, 변경 없음 push, 기존 커밋 push, 취소, Working Copy 미전환의 사례별 기록([[E_THREE_SHORTCUT_PHONE_EDGE_CASES]]) |
| 템플릿·캡처 파일명·Note Toolbar·Base 카드 | 컨테이너 테스트, view 평가, Mac Obsidian 렌더([[E_USABILITY_TESTS]], [[E_USABILITY_BASES]], [[E_USABILITY_MAC_RENDER]]) | iPhone의 툴바·캡처·인라인 제목·카드([[E_USABILITY_PHONE_DEVICE]]) |
| 폰 Notebook Navigator·Style Settings·대시보드 밀도 | 일회용 Vault의 모바일 에뮬레이션([[E_PHONE_NAVIGATOR_LOAD]], [[E_PHONE_MOBILE_DENSITY]]) | iPhone의 플러그인 로드·렌더·Tasks JavaScript 설정([[E_PHONE_NAVIGATOR_DEVICE]]) |
| Tasks·Weekly Review 대시보드와 툴바 갱신 | Mac 렌더, Note Toolbar가 외부 설정 변경을 다시 읽지 않는 원인([[E_DASHBOARDS_MAC_RENDER]], [[E_PHONE_TOOLBAR_RELOAD_CAUSE]]) | iPhone 강제 종료 후 갱신과 모바일 렌더([[E_DASHBOARDS_PHONE_DEVICE]]) |

원격 전달은 대상별로 구별합니다. 폰 툴바 설정은 push된 Vault commit `1d89494319`에서 관측되었습니다([[E_PHONE_TOOLBAR_RELOAD_CAUSE]]). 세 서명 단축어는 소유자가 iPhone에 전달해 쓰고 있다고 보고했습니다([[E_THREE_SHORTCUT_DELIVERY]]).

밀도 측정은 Task 행 28px 시점의 기록입니다. 이후 참조 프리셋은 행 최소 높이 기본값 35px와 폰 폴더 매핑을 갖게 되었고 설정값만 정적으로 확인했습니다([[E_MOBILE_PROFILE_32DE202_CONFIG]]). 35px 렌더([[E_MOBILE_PROFILE_32DE202_RENDER]]), 실제 iPhone의 툴바([[E_MOBILE_PROFILE_32DE202_PHONE]]), Vault CSS 사본과의 일치([[E_MOBILE_PROFILE_32DE202_VAULT_CSS]])는 확인하지 않았습니다.

## 실제 환경에서 확인한 핵심 경로

**정리와 강화**는 실제 Obsidian 요청에서 Hermes 모델 역할을 거쳐 제안과 보고서를 만든 기록이 있습니다. 사용자가 제안을 적용한 기록도 있습니다([[E_REAL_ROLE_SMOKE]], [[E_USER_PROPOSAL_APPLY]]). 이 초기 스모크가 이후의 모든 역할 설정 변경까지 증명하지는 않습니다.

현재 `kos-classifier`의 Terra high 경로는 별도 설치와 실제 단독 단계 호출까지 확인되어 있습니다. 합성 아이디어 하나를 `idea`·`seed`로 제출했고 실제 Vault 24개 Markdown 파일은 보존했습니다([[E_CLASSIFIER_TERRA_INSTALL]], [[E_CLASSIFIER_TERRA_LIVE]]). 반면 공유 System One 도구를 새로 받은 `linker`·`connector`·`challenger`·`synthesizer`의 새 실제 모델 호출은 기록상 미실행입니다([[E_SHARED_SYSTEM_ONE_MODELS]]).

**규격화**는 실제 Owner에서 System One이 `status: draft`를 `seed`로 매핑한 미리보기와 취소, 그리고 자동 경로가 값을 쓰고 되돌릴 수 있는 변경 기록을 남긴 관찰이 있습니다([[E_SYSTEM_ONE_LIVE]], [[E_BINARY_POLICY_AUTO_STANDARDIZE]]). 따라서 “자동 쓰기는 아직 한 번도 확인하지 않았다”는 설명은 현재 기록과 맞지 않습니다.

**검색**은 로컬 Ollama 임베딩과 실제 Obsidian의 의미 검색·관련 노트 결과까지 확인했습니다([[E_REAL_SEMANTIC]], [[E_SYSTEM_ONE_LIVE]]). 적절한 유사도·확률 문턱은 실제 노트를 더 보며 조정할 대상이지, 스모크 통과만으로 품질이 확정된 값은 아닙니다.

**예약·데일리·알림**은 Owner 내부 스케줄러의 실제 슬롯 실행, 서버 시계 지연 수정 뒤 수동 규격화 완료, 실제 데일리 생성·인계·Discord 전달 기록이 있습니다([[E_REAL_SCHEDULER_SLOT]], [[E_JOB_WINDOW_LIVE]], [[E_DAILY_V2_LIVE]]). 마지막 데일리 관찰은 오늘 노트에 네 구역과 이월 항목 4개를 만들고 과거 항목을 표시한 실행입니다. 다섯 기본 작업이 모두 자연 예약 시각에 지속적으로 실행된다는 장기 관찰과는 다릅니다.

**사이드바**는 실제 Obsidian에서 인라인 기능·검색 결과·좁은 폭·테마를 확인했고, 1.3.0의 System One 결정 줄도 확인했습니다. 후자의 시각 근거는 화면 잠금 상태에서 얻은 사이드바 CDP 렌더라는 한계가 있습니다([[E_SIDEBAR_INLINE_GUI]], [[E_SYSTEM_ONE_CLIENT_GUI]]). Home·Tasks의 최신 데일리 표시 질의는 실제 Obsidian 화면에서 아직 확인하지 않았습니다([[E_HOME_TASKS_DEVICE]]).

**Gateway와 Experience**는 기능 테스트의 범위와 실제 다른 Operation의 수신·응답을 구별해야 합니다. 현재 기록에는 실제 Gateway 왕복이나 HermesTrace 수신기까지의 연동 완료 근거가 없습니다. 다음 확인 대상은 [[roadmap]]에 모았습니다.

## 구현을 대조하며 발견한 연결 한계

공유 `system_one` 도구는 내부 처리기에서 선택지 목록을 받도록 만들어져 있지만, **현재 Hermes와 Owner를 잇는 HTTP 입력 검사가 그 목록을 받지 못합니다.** 도구 선언은 `choices`를 문자열 배열로 내보내는 반면 ExOps 검사는 문자열·객체·정수만 처리하므로, 배열을 실어 보내면 도구 본체에 도달하기 전에 `invalid argument choices`로 거절되는 구조입니다.

이는 [도구 선언](src/knowledgeos/roles.py)과 [HTTP 검사](src/knowledgeos/exops.py)를 대조한 정적 확인입니다. 이번에 실제 모델 호출로 재현한 결과는 아닙니다. 선택지 없는 예/아니오 질문이나 분류기의 대상 힌트 호출과는 다른 경로입니다. 기존 인프로세스 집중 테스트가 이 HTTP 연결까지 확인한 것으로 읽으면 안 됩니다.

이 집필 작업은 런타임을 수정하지 않습니다. 필요한 수정과 HTTP 경계 검증을 [[roadmap]]에 남겼으며, 기능 페이지에서도 해당 경로를 완전히 검증된 실제 동작으로 단정하지 않습니다.

## 검증 기록을 읽을 때의 구별

| 근거 | 확인하는 것 | 이것만으로 알 수 없는 것 |
|---|---|---|
| 소스·추적 검사(`static`) | 설정·구현·인수 ID가 연결되어 있음 | 실제 모델·장치 동작 |
| 테스트·실행(`runtime`) | 기록에 지정된 환경에서 시나리오가 실행됨 | 실제 호스트인지 여부는 환경 기록을 봐야 함 |
| 산출물(`artifact`) | 생성 파일·해시·이미지 등의 결과 | 그 설치물이 현재 실행 중인지 |
| 설치(`deployment`) | 특정 구성이나 파일이 호스트에 반영됨 | 모든 경로를 실제로 호출했는지 |
| 실제 서비스(`external_service`) | 모델·Ollama·Discord 등의 실제 응답 | 장기간 품질과 신뢰성 |
| 장치(`device`) | 명시한 화면과 조작의 관찰 | 다른 화면·버전·장치의 동작 |
| 의미 대조(`semantic`) | 특정 해석이나 충돌의 해소 | 배포·실행 성공 |

기능 테스트는 실제 Temporal 개발 서버와 LangGraph를 사용하지만, 모델은 스크립트 응답을 사용합니다. Hermes·launchctl·시계 대역을 쓰는 테스트도 있으므로 통과 숫자를 실제 모델 호출 횟수처럼 읽지 않습니다. `not_run`은 미실행, `blocked`는 확인이 막힘, `unknown`은 결과를 확정하지 못함이며 모두 단순 실패와 다릅니다.

아래는 빠짐없는 원기록을 찾아보기 위한 부록입니다. 기능의 처리 순서는 각 기능 본문에서 읽을 수 있습니다.

## 목표 기록

{{state:goals}}

## 인수 기록

{{state:accepts}}

## 실행·설치·검사 근거

{{state:evidence}}

## 결정 기록

{{state:decisions}}
