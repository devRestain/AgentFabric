# 실행 구조: 요청에서 파일이 만들어지기까지

KnowledgeOS는 버튼마다 별도 에이전트 앱을 띄우는 구조가 아닙니다. **하나의 Owner 프로세스가 요청을 받고, 오래 걸리는 작업은 Temporal에 맡기며, 모델이 필요한 단계에서만 해당 Hermes Profile을 호출합니다.** 이 페이지는 기능 설명에 공통으로 등장하는 실행 장치를 연결합니다.

## 전체 구조를 그림으로 읽기

{{svg:system-map}}

위쪽은 요청을 넣는 입구, 가운데는 판단과 기록을 맡는 Owner, 양쪽은 저장소와 실행 장치입니다. 전체 흐름은 항상 **입력(Obsidian·CLI·콘솔·Gateway) → Owner 접수(ExOps/InterOps 경계와 정책·영수증 검사) → 제한된 실행과 결과(즉시 응답 또는 Temporal/LangGraph Work 후 Vault·State 기록)** 순서로 움직입니다. 이 그림은 코드의 연결을 설명하며 해당 서비스가 지금 실행 중이라는 표시가 아닙니다. 같은 연결을 아래 본문에서 문장과 표로 따라갈 수 있습니다.

## 코드와 기능 연결 지도 (인터랙티브)

위 개념도에서 더 들어가면, 아래 지도에서 기능 명세와 공개 Python 모듈의 연결을 살펴볼 수 있습니다. 위키·문서 목록, 공개 소스의 import, [인수 예시 추적표](docs/CAPABILITY_TRACE.md)를 빌드할 때 정적으로 읽어 만든 지도입니다. **현재 Owner의 실행 상태나 실행 중인 Work의 LangGraph를 보여주는 화면은 아닙니다.** 기능에서 모듈로 향하는 ‘구현 연결’의 인수 ID는 소스 대응 근거이며, 테스트 통과나 배포 완료 표시가 아닙니다.

노드를 누르면 검사 패널에서 상태·모듈 통계와 연결 근거를 읽고, 위키나 실행되지 않는 **소스 뷰어**를 열 수 있습니다. 기능 노드의 `contract`는 명세를 뜻합니다. 공개 목록에 없는 추적 참조는 텍스트 정보로만 남으며 소스 링크를 만들지 않습니다. 검색과 연결 강조로 범위를 좁히고, 좁은 화면에서는 **표로 보기**를 사용할 수 있습니다.

{{graph:code-map}}

## Core 고정값, 선택적 OperationKit, 소유 표면 경계

KnowledgeOS는 AgentFabric의 정적 계약 계층(`Core/`)을 따르면서도 실행·정책·문서 소유권을 내부에 남깁니다.

- **`config/core-adoption.json`에 고정된 Core 릴리스 정렬과 과거 Core `0.21.1` 호스트 Runtime 설치·수동 State 호환성 채택(Owner 미기동)**: [core-adoption.json](config/core-adoption.json)과 [core_records.py](src/knowledgeos/core_records.py)가 `config/core-adoption.json`에 고정된 Core 릴리스·다이제스트·의미 번들 고정값을 읽습니다(라이브 Runtime·State 재활성화 없음). 과거 Core `0.21.1` 채택 당시 호스트 `Runtimes/knowledgeos/.venv`에 `uv sync --frozen --no-dev`로 `knowledgeos`·`operationkit` 편집 가능 패키지를 고정 설치했고, `States/Operations/knowledgeos/`는 기존 형식·이력·미해결 기록·과거 고정값을 덮어쓰지 않고 복구용 백업 사본에서 수동 컴파일 호환성까지 확인했습니다([README](README.md)). 다만 이는 비활성 호환성 채택이며, 기존 온디맨드 정책을 유지한 채 Owner 서비스(`127.0.0.1:8765`, LaunchAgent)를 기동하지 않았습니다(`not_run`).
- **이미 재사용 중인 `OperationKit`은 선택 사항이며 권한이 아닙니다**: KnowledgeOS(`pyproject.toml`, [exops.py](src/knowledgeos/exops.py), [interops.py](src/knowledgeos/interops.py), [c10_gateway.py](src/knowledgeos/capabilities/c10_gateway.py), [core_records.py](src/knowledgeos/core_records.py), [hermes.py](src/knowledgeos/hermes.py))는 공유 라이브러리 `OperationKit`의 표준 JSON 다이제스트, ExOps HTTP 검사, InterOps 프레임·허가 헬퍼, Hermes 설정 매핑, 위키 생성기를 재사용합니다. `config/core-adoption.json`에 고정된 Core 릴리스 계약(`Core/contracts/catalog.json`)상 `OperationKit`은 `Core/` 밖의 선택적 보조 구현일 뿐 필수 요소가 아니며, 접수·인증·수신 허가·쓰기 권한을 대신 갖지 않습니다.
- **소유자가 선택한 Obsidian 네이티브 문서 흐름과 로컬 관리 콘솔, 그리고 별도 서버의 정적 위키 배포 경계**: `config/core-adoption.json`에 고정된 Core 릴리스는 Operation마다 노출·인증·표면 구성을 직접 정하도록 허용하며, KnowledgeOS는 기존 Mac 로컬 정책을 그대로 유지합니다. 모든 문서 작성·검토·제안 결정·호출은 Obsidian(코어/커뮤니티 플러그인과 [Thin Client](thin-client/main.js))에서 처리하고, ExOps(`127.0.0.1:8765`)는 별도 로그인·토큰 없이 Mac loopback 전용(`Host`·`Origin`·JSON 검사, CORS 없음)으로만 열며 원격으로 옮기거나 외부에 노출하지 않습니다. `frontend/` 브라우저 관리 콘솔은 소유자가 선택한 선택적 로컬 관리 표면입니다. 이와 별도로 `Sites/knowledgeos/`는 교육용 위키와 소개만 담당하며, 운영(production) 정적 위키 배포 대상은 이 개발 Mac이 아니라 비공개 tailnet으로 연결된 별도의 서버 컴퓨터입니다(개발 중 Mac loopback 미리보기는 일회용 확인용일 뿐 운영 배포가 아닙니다).
- **InterOps 기반 역할 비권한 원칙**: KnowledgeOS·ExecutiveOffice·HermesTrace의 기반 Operation(`foundation`) 구분은 경로 안내용 이름일 뿐 자동 요청 권한이 아닙니다. 모든 Operation 간 교환은 발신 측의 명시적 `INTEROP_REQUEST` 권한과 수신 측의 인증된 허가가 모두 있을 때만 성립합니다([[c10]]).

## 요청이 들어왔다고 모두 Graph가 도는 것은 아닙니다

사이드바의 “관련 노트 찾기”와 “정리 요청”은 서로 다른 길을 갑니다. 앞의 요청은 검색 서비스가 후보를 골라 바로 돌려줍니다. 뒤의 요청은 입력 노트를 고정하고 Work를 만든 뒤, 팀의 Graph 실행과 평가를 거쳐 제안 파일을 만듭니다.

Owner의 접수 코드는 기능 카탈로그에서 요청 이름과 허용 매개변수를 찾고 해당 처리기로 넘깁니다. 처리기가 즉시 결과를 돌려줄 수도 있고, **WorkDraft라는 실행 초안**을 돌려줄 수도 있습니다. 후자의 경우에만 Owner가 Work 기록을 만들고 실행 엔진에 맡깁니다. 따라서 Director라는 접수 책임을 지난다는 말이 `kos-director` 모델을 매번 부른다는 뜻은 아닙니다.

자유 요청은 한 단계가 더 있습니다. System One이 요청 문장만 보고 명백히 기능 밖인 요청을 거를 수 있고, 나머지는 `kos-director`가 기존 명령 하나로 번역합니다. 그 명령은 다시 같은 정형 접수 코드를 지납니다. Director 모델이 새 기능·평가 기준·예산을 만드는 경로는 없습니다([[c11]]).

## 한 Work가 실제로 실행되는 순서

정리 요청을 예로 들면 다음과 같습니다. 각 기능에서 달라지는 부분은 [[c1]], [[c2]], [[c4]] 등의 설명으로 이어집니다.

1. **접수와 입력 고정.** Owner가 요청 ID와 영수증을 남기고, 대상과 기준을 담은 WorkSpec 및 입력 스냅숏을 State에 기록합니다. 사용자가 실행 도중 노트를 고쳐도 모델이 읽은 판본과 현재 파일을 구별할 수 있게 됩니다.
2. **Temporal 시작.** `knowledgeos.work.v1` Workflow를 Work에 연결합니다. Workflow ID는 Operation ID와 Work ID를 합친 것이므로 같은 Work를 다시 붙잡을 때 새 작업을 임의로 만들지 않습니다.
3. **실행 순서 선택.** Team이면 Manager가 팀원 목록과 순서를 제출합니다. Officer이면 이미 정해진 정적 처리기 하나를 선택합니다.
4. **Graph 구간 시작.** Owner가 검증한 순서에 맞는 LangGraph를 고르고 구간 기록을 엽니다. 팀원들이 순서대로 중간 결과를 남깁니다.
5. **평가.** 정적 검사, 필요한 경우 모델 의미 평가, 최종 판정 저장을 따로 수행합니다. 어떤 기준이 부족한지도 이때 기록합니다.
6. **반영 또는 후속 구간.** 모두 만족하면 기능별 마무리 처리기가 제안·보고서 등을 씁니다. 부족하면 Team만 예산 안에서 후속 Graph를 만들 수 있습니다. 평가 미충족을 성공 파일로 포장하지 않습니다.
7. **종료.** Team은 성공적인 반영 뒤 Manager의 TeamReview를 남깁니다. 마지막으로 Work와 요청 영수증에 결과를 연결해 클라이언트가 읽게 합니다.

규격화 미리보기처럼 이 실행 결과가 `awaiting_confirmation`인 경우도 있습니다. 계산과 평가가 끝났어도 사용자가 확정하기 전에는 원본 반영이 끝난 것이 아닙니다.

## Manager가 만드는 Graph는 얼마나 자유로운가

현재 구현의 Graph는 **허용된 팀원을 한 번씩 배치하는 직렬 목록**입니다. Manager가 임의의 Python 코드, 병렬 분기, 순환, 새로운 역할을 작성하는 방식이 아닙니다. 제출물에는 팀원 순서와 “마지막에 평가”라는 표시만 들어갑니다.

정리는 `scout → classifier → linker` 같은 순서를, 강화는 `retriever → connector → challenger → synthesizer` 같은 순서를 사용할 수 있습니다. 이것들은 가능한 사례이지 모든 요청의 고정 파이프라인은 아닙니다. Manager는 팀원 풀과 기능별 제약 안에서 필요한 구성을 고릅니다.

Owner는 다음을 확인한 뒤에만 구간을 엽니다.

- 목록이 비어 있지 않고, 그 팀의 허용된 역할만 들어 있는가.
- 같은 팀원을 한 구간에서 두 번 부르지 않는가.
- 기능이 마지막 생산자를 지정했다면 그 역할로 끝나는가.
- 남은 생산자 호출 예산 안에 있는가.
- 후속 구간이면 각 팀원이 실제로 남은 기준을 다루는가.

평가 노드는 Owner가 끝에 붙입니다. Manager가 평가자의 입력·지시·모델·위치를 바꾸려 하면 거절됩니다. 이미 시작한 Graph를 고치는 대신, 미충족 기준을 담은 RemainingWork에 따라 **다음 구간**을 새로 만듭니다. 현재 Team 기본 한도는 총 2구간·생산자 6회이며 정적 팀원도 이 호출 수를 씁니다. 같은 부족이 후속 구간에도 남으면 종료합니다.

Officer도 LangGraph를 사용합니다. 다만 Manager는 없고 **Officer 처리기 하나 → 평가**로 고정됩니다. “코드로 실행한다”와 “Temporal·Graph를 쓰지 않는다”는 같은 말이 아닙니다.

## Temporal과 LangGraph가 만나는 정확한 지점

Owner는 Temporal 서버의 작업을 받는 Worker도 함께 실행합니다. 기본 접속은 `127.0.0.1:7233`, 네임스페이스는 `knowledgeos`이고, 작업 큐는 State 경로에서 구한 식별값으로 구분합니다. 서버가 모델을 실행하는 것이 아니라, **Owner 쪽 Worker가 모델과 처리기를 실행하고 서버가 이력을 보존**합니다.

Host 레시피는 Hermes를 호출하는 호스트 Owner가 접속하도록 frontend 하나만 호스트 루프백에 공개합니다. PostgreSQL과 스키마 도구는 internal private 네트워크에 남고 Server만 별도의 포트 공개용 네트워크에도 참여합니다. frontend에는 인증이 없어 같은 호스트의 프로세스가 접근할 수 있습니다. `start --port`로 기본 7233을 바꾸면 Owner의 `settings.runtime.address`도 맞춰야 하며, `service.py status`가 실제 공개 주소와 Compose 프로젝트·private 네트워크를 알려 줍니다. Host와 Owner 모두 네임스페이스를 자동 생성하지 않으므로 Operation 소유자가 최초 한 번 생성합니다. digest 고정 admin-tools 컨테이너로 실행하는 명령은 [README의 Owner 실행 안내](README.md)에 있습니다.

Work Workflow는 `begin`, `compose`, `open` 단계를 거쳐 승인된 LangGraph를 호출합니다. Graph의 각 생산자 노드는 `produce` Activity를 실행합니다. 평가 노드 안에는 `evaluate_static → evaluate_model → evaluate_commit`이라는 세 Activity가 있습니다. Graph가 끝나면 Workflow가 `commit`, 필요한 `review`, `settle`을 이어 갑니다.

Activity는 외부 작업을 할 수 있는 실행 단위입니다. 한 모델 팀원의 도구 호출과 형식 오류 교정 턴까지 하나의 생산자 Activity 안에서 진행됩니다. **도구 호출 하나마다 별도 Workflow를 만드는 구조는 아닙니다.** 의미 평가가 필요 없을 때 `evaluate_model` 단계는 지나가되 Hermes는 호출하지 않습니다.

실행 가능한 역할 순서들은 Worker 시작 때 LangGraph로 등록됩니다. Manager가 제출한 목록을 검증한 뒤 정확히 일치하는 등록 Graph를 사용합니다. 구간에는 선택된 노드·간선·Graph 식별값도 남습니다.

미리보기 확정처럼 대기 중 Work에 붙는 사용자 결정은 별도 `knowledgeos.action.v1` Workflow가 처리합니다. 모든 클릭이 이 Workflow인 것은 아니며, 각 기능의 접수 처리기가 어느 경로인지 결정합니다([[c6]], [[c11]]).

### 재시작과 시간 초과는 어떻게 보이는가

각 Activity는 시작 의도(`intent`)를 먼저 State에 기록하고, 끝나면 결과를 담은 완료 영수증(`completed`)을 저장합니다. 원래 Activity의 최대 시도는 1회이며, 시간 초과가 나도 모델 호출·알림·파일 쓰기를 자동 재실행하지 않습니다. **Workflow 이력을 이어 가는 것과 결과를 모르는 외부 작업을 다시 보내는 것은 다릅니다.** 실행 코드나 역할 선언의 고정값이 달라지면 진행 중 Work를 새 구현으로 조용히 바꿔 이어 가지도 않습니다.

시간 초과 뒤에도 원래 처리기가 Work 잠금을 쥐고 있을 수 있습니다. 복구는 잠금을 0.05초만 시도하고, 아직 사용 중이면 복구 의도를 쓰기 전에 `PhaseStillRunning`으로 돌아옵니다. 이 경우에만 Workflow의 결정적 타이머로 간격을 늘려 다시 확인합니다. Temporal 쪽 확인 Activity ID는 매번 다르지만 Owner에 남기는 복구 단계 ID는 하나입니다. **Activity 제한 시간의 4배 또는 최대 64회 시도**에 이르면 잠금 없이 남은 기록을 확인하는 경로로 넘어갑니다. 잠금 대기만 하다가 복구도 원래 시간 제한을 소진하는 방식이 아니며, 원래 단계의 재시도도 아닙니다([[RUN-4]]).

복구 정산은 다음 순서로 이루어집니다.

1. **해당 구간의 commit 완료 영수증이 있으면 그 `done` 그대로 정산합니다.** 성공뿐 아니라 이미 기록된 실패·결과 불명도 그대로 사용하므로 새 unknown을 덧붙이지 않습니다. TeamReview 시작 의도만 남았으면 회고만 `unknown`으로 표시하고 commit 결과는 바꾸지 않습니다([[RUN-1]]).
2. **실제 처리 중인 단계 의도가 남아 있으면 결과 불명입니다.** 복구·정산 단계는 제외하고, 실제 단계 ID가 하나 이상 든 `phases`로 `runtime_phase` unknown을 남깁니다. 빈 목록을 근거로 unknown을 만들거나 해당 단계를 다시 실행하지 않습니다([[RUN-3]]).
3. **완료 commit도 미해결 의도도 없고 commit을 시작하지 않았다면 실패입니다.** 시간 초과로 아무것도 쓰지 않았다는 안내와 함께 `failed`로 끝나며 unknown을 만들지 않습니다. 차단된(`fenced`) commit은 Work의 효과 요약뿐 아니라 commit 시작 이후의 영속 효과 저널도 확인합니다. 반영된 쓰기, 결과 없이 남은 쓰기 의도, 읽을 수 없는 저널이 있으면 “쓰지 않았다”고 단정하지 않습니다. commit 단계와 확인 가능한 영향 경로를 담은 unknown으로 남깁니다([[RUN-2]], [[RUN-3]]).
4. **이미 남긴 파생 결과나 발송 결과를 지우지 않습니다.** Vault 효과가 없는 임베딩 차단은 저장 완료된 색인 체크포인트를 유지하고 미저장 변경만 버린 뒤, 다음 실행이 남은 노트를 처리한다고 안내하며 `failed`로 끝납니다([[RUN-8]]). Vault 효과가 없는 차단된 요약 commit에서 이미 발송을 시작했다면, 정확히 같은 요청의 `digest/<request_id>` 알림 기록을 찾아 `notice_id`와 실제 `delivery`를 보존하며 `failed`로 끝납니다. 전달 완료든 전달 결과 불명이든 “아무것도 쓰지 않았다”고 하지 않고, 새 runtime unknown이나 재발송도 만들지 않습니다. 알림 자체의 기존 unknown은 그대로 남습니다([[RUN-9]]).

사용자 확인을 처리하는 Action의 보수적 복구는 [[c11]]에 설명합니다.

### 늦게 돌아온 실행이 쓰지 못하도록 막는 방법

Activity 기본 제한은 120초이며 `settings.runtime.activity_timeout_seconds`로 정합니다. Worker의 제한 시간, C2의 System One 질문 예산, C3의 임베딩 예산은 공통 `runtime_clock.awake_clock()`을 사용합니다. Linux에서는 절전 중에도 흐르는 `CLOCK_BOOTTIME`, Darwin에서는 `CLOCK_MONOTONIC`, 그 밖에서는 `time.monotonic()`을 선택합니다. 테스트는 이 시계를 주입해 실제 절전 없이 만료를 재현합니다. Temporal 서버의 `started_time`과 호스트 벽시계를 비교하지 않으므로 **서버 시각이 뒤처진다는 이유만으로 현재 Activity를 차단하지는 않습니다**([[RUN-6]]).

이처럼 늦은 실행의 쓰기를 막는 유효성 검사를 **fence**라고 부릅니다. 로컬 시계만으로 서버의 시간 초과를 모두 알 수는 없습니다. 따라서 반영·효과 경계에서는 **정확한 namespace·Workflow ID·run ID의 Activity ID와 attempt가 서버에서 아직 `STARTED`인지**도 짧은 제한 시간 안에 조회합니다. 서버 확인이 실패하거나 늦거나 신원이 다르면 쓰기를 허용하지 않는 방식으로 닫힙니다. 임베딩 응답처럼 오래 걸릴 수 있는 처리 뒤와 색인 저장·알림 발송 직전에도 다시 검사합니다. 현재 세대의 실행이 차단되면 결과 없는 `fenced` 영수증에 시각과 이유를 남기고, 이미 교체된 세대의 실행은 그 영수증조차 쓸 수 없습니다([[RUN-5]]).

이는 heartbeat도, 서버 검사와 Vault·색인 쓰기를 한 거래로 묶는 원자적 임대도 아닙니다. **검사가 끝난 직후부터 실제 쓰기 사이의 경합은 남으며, 이미 외부로 발송한 알림은 회수할 수 없습니다.** heartbeat와 배터리 절전 중 예약 작업 미루기는 보류된 상태입니다([[status]]).

### Work를 시작하기 전에 Temporal 서버 시계를 맞추는 방법

Activity 제한 시간은 워커 쪽에서는 위의 절전 포함 시계로 재지만, **실제로 시간 초과를 선언하는 쪽은 Temporal 서버**입니다. Mac에서 Host Temporal은 Colima의 Docker VM 안에서 돌고, 이 VM은 Mac이 잠들면 함께 멈췄다가 깨어난 뒤 잠든 시간만큼 늦은 시계로 다시 움직입니다. 그 상태에서 시작한 Activity는 늦은 시각으로 기록되고, 나중에 VM의 NTP가 시계를 한 번에 앞으로 당기는 순간 실제 실행 시간과 무관하게 제한 시간이 지난 것으로 판정됩니다.

그래서 `serve --start-host-temporal`로 켠 Owner는 Workflow를 시작하거나 이어 가기 직전에, 호출한 스레드에서(Temporal SDK의 이벤트 루프가 아닌 곳에서) Host 명령 `Runtimes/Temporal-runtime/service.py sync-clock`을 실행합니다([`host_temporal.py`](src/knowledgeos/host_temporal.py), [`temporal_runtime.py`](src/knowledgeos/temporal_runtime.py)).

- **언제**: Owner를 켠 뒤 첫 Work에서 한 번, 그 뒤에는 Mac이 1초 이상 더 잠들었던 경우에만 다시 실행합니다. 잠든 시간은 `runtime_clock.suspended_seconds()`로 잽니다. Darwin에서는 절전 시간이 포함되는 `CLOCK_MONOTONIC`과 절전 시간이 빠지는 `time.monotonic()`의 차이, Linux에서는 `CLOCK_BOOTTIME`과 `CLOCK_MONOTONIC`의 차이입니다.
- **무엇을 하나**: Host 명령이 실행 중인 PostgreSQL 컨테이너로 VM 시계를 세 번 읽어 Mac 시계와 비교합니다. 차이가 0.5초 이하면 아무것도 바꾸지 않습니다. 그보다 크면 고정된 PostgreSQL 이미지로 만든 일회용 컨테이너(`CAP_SYS_TIME`만 부여, 네트워크 없음, 이미지 내려받기 없음)에서 VM 시계를 Mac 시각으로 옮기고, 다시 읽어 차이가 0.5초 안인지 확인합니다. macOS가 아니면 Docker가 호스트 시계를 그대로 쓰므로 아무것도 하지 않습니다.
- **실패하면**: 오류를 Owner 로그(stderr)에 남기고 Work는 그대로 시작합니다. 맞추지 못한 상태로 기록되므로 다음 Work 직전에 다시 시도합니다. 여러 Work가 동시에 시작돼도 맞추기는 한 번에 하나씩만 실행됩니다.
- **적용되지 않는 경우**: 플래그 없이 켠 `serve`, loopback이 아닌 Temporal 주소, Host Temporal 서비스가 설치되지 않은 경우에는 맞추기를 하지 않습니다([[SUR-11]]).

Work 실행 도중에 Mac이 실제로 잠들면 그 시간만큼 실제로 흐른 것이므로 시간 초과가 날 수 있습니다. 이 경우는 위의 복구와 fence가 정산합니다.

## 실제 Hermes Profile 목록

모델 역할은 다음 아홉 Profile입니다. 모델 공급자는 모두 `openai-codex`이며 추론 노력은 `high`입니다. 이 표는 현재 소스 설정을 설명하며, 각 설정을 실제로 실행해 본 범위는 [[status]]에서 구별합니다.

| Profile | 언제 호출되는가 | 모델 | 받는 정보와 제출물 |
|---|---|---|---|
| `kos-director` | 자유 요청을 정형 명령으로 바꿀 때 | `gpt-6.1-sol` | 기능 목록·허용 대상 → 명령 초안 또는 거절 |
| `kos-curation-manager` | 정리의 구성·후속 구성·TeamReview | `gpt-6.1-sol` | 팀과 기준·진행 요약 → 팀원 순서 또는 팀 회고 |
| `kos-thinking-manager` | 강화의 구성·후속 구성·TeamReview | `gpt-6.1-sol` | 팀과 기준·진행 요약 → 팀원 순서 또는 팀 회고 |
| `kos-classifier` | 정리의 분류 단계 | `gpt-6.1-terra` | 읽은 노트와 앞선 결과 → 분류 handoff |
| `kos-linker` | 정리의 연결 단계 | `gpt-6.1-terra` | 읽은 후보·분류 결과 → 링크 handoff |
| `kos-connector` | 강화의 연결 단계 | `gpt-6.1-terra` | 읽은 근거 → 연결·긴장 관계 handoff |
| `kos-challenger` | 강화의 반론 단계 | `gpt-6.1-sol` | 읽은 근거와 앞선 결과 → 빈틈·반론 handoff |
| `kos-synthesizer` | 강화의 보고서 단계 | `gpt-6.1-sol` | 근거와 중간 결과 → 인용이 있는 보고서 제출 |
| `kos-eval` | 의미 기준의 독립 평가 | `gpt-6.1-sol` | 기준·정적 검사·산출물과 인용 근거 → 기준별 판정 |

`scout`, `retriever`, 각 Officer는 Python 처리기입니다. 이 이름의 모델 Profile은 없습니다. 별도로 **`kos-ops`**가 있지만 모델이 아니라 Owner가 완성한 메시지를 Discord로 보내는 발송용 Profile입니다.

### Profile은 상시 팀원이 아니라 단계별 실행 환경입니다

Owner는 모델 단계가 필요할 때 `hermes -p <profile> acp` 하위 프로세스를 열고 세션을 만듭니다. 프로세스에는 그 단계 전용 `kos` MCP 도구 연결을 제공합니다. 도구 요청은 세션에 묶인 토큰으로 Owner의 해당 Work·역할에 연결됩니다. 모델이 Work ID를 써서 다른 작업을 선택하는 구조가 아닙니다.

모델은 허용된 도구로 문맥을 읽고 **제출 도구**를 호출해야 합니다. 채팅의 마지막 문장만으로는 결과가 접수되지 않습니다. 형식·인용 검증에 실패하면 같은 세션에서 진단을 받아 한 번 교정하고, 그 뒤 세션을 닫습니다. 다음 역할은 자신의 Profile과 새 세션으로 실행됩니다.

Profile 설치물은 공통 지침과 역할별 SOUL을 합친 `SOUL.md`, 모델·도구·학습 설정이 든 `config.yaml`입니다. 기본 파일·셸·브라우저 도구는 막고 역할별 Owner 도구와 허용된 학습 도구를 사용합니다. 모델·Profile을 사용할 수 없으면 실패가 드러나며 대체 모델로 몰래 바꾸지 않습니다.

## Hermes를 거치지 않는 두 모델 서비스

**System One**은 Owner가 OpenAI Decisions API에 직접 보내는 선택형 판단입니다. 기본 모델은 `gpt-6-luna`이고 Hermes Profile은 없습니다. 규격화의 제한된 속성 매핑, 관련 노트 거르기, 문서 관리 상태 제안, 자유 요청 사전 분류에 쓰입니다. 다섯 모델 팀원도 `system_one` 도구로 읽은 노트에 대해 질문할 수 있지만 Director·Manager·EvalOfficer에는 이 도구가 없습니다.

**임베딩**은 Owner가 로컬 Ollama에 직접 요청합니다. 기본 모델은 `qwen3-embedding:8b-q4_K_M`이며, 결과는 State의 의미 색인에 저장됩니다. Hermes 역할의 대화 모델과 별개입니다. 무엇을 임베딩하고 언제 다시 만드는지는 [[c3]]에서 설명합니다.

## 파일과 기록은 어디에 남는가

사용자가 읽을 제안·보고서·데일리는 Vault에 남습니다. 요청 영수증, WorkSpec, 입력 스냅숏, 단계별 handoff, 평가·효과·알림 기록과 벡터 색인은 State에 남습니다. Python 설치물·생성 Profile 배포본·로그는 Runtime(`Runtimes/knowledgeos-runtime/`, 다음 소유자 승인 활성화 시 재구성)에 있습니다. Hermes Profile의 세션·스킬·자격 증명 참조는 별도의 호스트 Profile 홈에 있습니다.

모델은 파일을 직접 수정하지 않습니다. 제출한 구조화 결과를 Owner가 검사하고 기능별 형식으로 렌더링합니다. 정리의 최종 반영은 **제안 파일 생성**이고, 그 제안을 사용자가 적용해 원본을 바꾸는 일은 별도 요청입니다. 강화는 보고서 파일을 만듭니다. 규격화와 데일리는 각자의 정해진 범위에서 기존 파일도 바꿉니다.

쓰기가 필요한 순간에는 현재 파일의 해시가 기대한 판본과 같은지 확인합니다. 달라졌다면 덮어쓰거나 자동 병합하지 않습니다. 노트의 `ai_policy`도 현재 값을 다시 확인합니다. `approve`만 대상이며 빠졌거나 비면 기본 `approve`, 그 외 알 수 없는 값은 `deny`입니다. `confidential` 표시는 이 이진 허용 여부를 바꾸지 않습니다.

## 구현 근거

- [요청 접수와 자유 요청 번역](src/knowledgeos/owner.py), [공통 실행 단계·Graph 검증·평가](src/knowledgeos/engine.py), [Core 고정값·레코드 컴파일](src/knowledgeos/core_records.py), [Core 채택 설정](config/core-adoption.json)
- [ExOps 경계](src/knowledgeos/exops.py), [InterOps 전송](src/knowledgeos/interops.py), [Work·Action Workflow와 실제 직렬 Graph](src/knowledgeos/temporal_workflow.py), [Worker·Graph 등록·실행 바인딩·서버 fence](src/knowledgeos/temporal_runtime.py), [공통 제한 시간 시계](src/knowledgeos/runtime_clock.py), [의미 색인 체크포인트](src/knowledgeos/semantic.py)
- [역할별 Profile·모델·도구](config/roles.json), [세션별 Hermes 호출](src/knowledgeos/roles.py), [Profile 생성·발송 어댑터](src/knowledgeos/hermes.py)
- [README 소유·경계 안내](README.md), [시스템 계약](OBSIDIAN_VAULT_BLUEPRINT.md), [[status]], [[glossary]]
