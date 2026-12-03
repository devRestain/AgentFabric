# 실행 구조

> [!note] 현재 방식(revision 1) 설명
> 이 페이지의 실행 구조(Dialogue pane, `--no-notify` 수거 방식)는 지금 실행되는 **revision 1**입니다. 아직 구현하지 않은 개편(revision 2) 계획은 [[redesign|개편 계획]]에 있습니다. [SPEC.md](SPEC.md)는 개편 목표를 기준으로 하므로 이 페이지의 설명과 다를 수 있습니다.

ProductForge는 모델 호출과 반복 제어, 상태 기록, 알림 발송을 한 셸 스크립트에 섞지 않습니다. **반복·재시도·대기 이력은 Host Temporal과 `temporalio-langgraph`가 맡고, 실제 모델 실행은 `hc`가 띄운 대화형 터미널 창에서 처리하며, 모든 실행 기록과 알림 대기열은 `States/Operations/productforge/`에 남깁니다.**

> [!status] 구현·관찰 범위
> Host Temporal `productforge` 네임스페이스 등록, `pf-worker` 실행, 대화형 `hc` 창 기반 `SpecRoundWorkflow`·`SpecMacroReviewWorkflow` 완료, Worker 강제 종료 후 실행 중인 창에 다시 붙는 복구, 한국어 템플릿 기반 Discord 발송, TypeSafe 키 저장·인증 확인은 실제 환경에서 관찰되었습니다([기반 준비 결과](docs/evidence/2026-11-30-foundation.md), [명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md)). 2026-12-01에는 실행 중 Host Temporal 서비스를 껐다 켜도 두 workflow가 실패·재시도 없이 끝났고, `BuildSegmentWorkflow`·`SpecChangeWorkflow`도 실제로 실행했습니다([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)).

## Host Temporal과 `temporalio-langgraph`

ProductForge는 호스트가 제공하는 공유 Temporal 서비스(`127.0.0.1:7233`) 위의 전용 네임스페이스 `productforge`(이력 보존 720시간)와 작업 큐 `productforge`를 사용합니다. 정확한 버전은 [실행 환경 고정값](config/runtime-binding.json)에 고정되어 있습니다(`temporalio 1.37.0`, `temporalio-langgraph 1.0.0`, `langgraph 1.2.24`, Temporal Server `1.31.3`, PostgreSQL `16.14`). Host Temporal 서비스는 평소 꺼 두고 작업할 때만 Host 제어 스크립트(`Runtimes/Temporal-runtime/service.py`)로 켭니다.

- **역할 분리**: LangGraph `StateGraph`는 **메모리 내 체크포인터(`InMemorySaver`)만** 사용합니다([workflows.py](src/productforge/workflows.py), [config.py](src/productforge/config.py)). 영속 이력·루프·재시도·시간 제한은 Temporal이 전담합니다.
- **Workflow와 Activity 경계**: 상태 전이·분기·알림 일정 계산은 Workflow 안에서 결정적으로 실행되고, 모델 창 실행·Git 커밋·검증 명령·알림 발송 같은 외부 효과는 모두 Temporal Activity(`execute_in: "activity"`)로 실행됩니다([graph.py](src/productforge/graph.py), [build_graph.py](src/productforge/build_graph.py)).

## 단일 `pf-worker` 프로세스

모델과 Activity를 실제로 수행하는 주체는 호스트 가상환경(`Runtimes/productforge/.venv`)에서 실행되는 단일 Worker 프로세스 `python -m productforge.worker`입니다([worker.py](src/productforge/worker.py)).

- **실행 위치**: Manager는 `hc run --bg --no-notify --outlive-parent --name pf-worker --cwd <repo_root>`로 기계당 하나의 `pf-worker` 터미널을 띄웁니다(`productforge-runtime` skill). 시작 전에는 `hc ls`, `hc get pf-worker`, `temporal task-queue describe`로 기존 Worker와 폴러 상태를 먼저 확인해 중복 실행을 막습니다.
- **등록 대상**: `create_worker`는 네 가지 Workflow(`SpecRoundWorkflow`, `SpecMacroReviewWorkflow`, `SpecChangeWorkflow`, `BuildSegmentWorkflow`), 두 가지 LangGraph 토폴로지(`spec_round`, `build_segment`), 그리고 알림·명세 커밋·거시 검토·제출 조건 검사·구현 작업·검토·인수 기준 평가 Activity를 등록합니다. 로그는 `States/Operations/productforge/worker.log`에 남습니다.

## 역할 배정과 skill 고정

어떤 역할을 어떤 harness·모델·effort가 맡는지와 각 역할이 쓰는 skill은 [config/executors.json](config/executors.json) 한 곳에만 있습니다([executors.py](src/productforge/executors.py)).

- **harness**: CLI 하나를 띄우는 방법입니다. 명령 틀(`{model}`, `{effort}`, `{brief}` 등의 자리), 모델 별칭, 허용 effort, 띄우기 전에 써 둘 파일을 적습니다. 지금은 `antigravity`(`agy`), `pi`, `claude`(Claude Code) 세 가지입니다.
- **역할**: 실행자를 `<harness>:<모델 별칭>:<effort>`로 적고(예: `pi:gpt-6.2-sol:high`), 반드시 쓰는 skill(`use`)과 쓰지 않는 skill(`deny`)을 적습니다. 실행자가 둘인 구현 역할은 계획 안의 작업마다 번갈아 쓰고, 작업에 `harness`를 적으면 그쪽으로 고정합니다.
- **새 모델·새 harness**: 새 모델은 별칭 한 줄, 새 harness는 항목 하나(필요하면 템플릿 파일 하나)를 더하면 되고 코드는 바꾸지 않습니다. 잘못된 별칭·effort·skill 이름은 불러올 때 바로 거부합니다.
- **skill 고정**: 역할의 skill(`worker-skills/`)을 금지 목록과 함께 역할 안내문 하나로 묶어 system prompt에 넣고, harness 자체의 skill 탐색은 끕니다(`pi --no-skills`, Claude Code `--disable-slash-commands`, Antigravity는 기본 구성을 뺀 전용 agent). 그래서 worker는 자기 역할의 skill만 가지며, 저장소의 `branch-flow` 같은 skill은 읽지도 따르지도 않습니다.
- **Claude 모델은 Claude Code로**: pi로 Anthropic 구독을 쓰면 요금제 한도가 아니라 추가 사용량(토큰당 과금)으로 청구된다는 경고가 떠서, Sonnet·Opus 역할은 Claude Code로 돌립니다(MCP 없음, 사용자 설정만, 도구 6가지).
- **pi worker 전용 설정**: `Runtimes/productforge/harness/pi`(프로젝트 신뢰 안 함, 기본 도구만, 확장·MCP 없음, 로그인은 사용자 pi 로그인에 연결).
- **확인 명령**: `python -m productforge.executors check`(검사만), `install`(생성 파일 쓰기), `argv <역할>`(명령 출력).

blacksmith 자신의 설정(모델 `gpt-6.2-sol`, reasoning high, 쓰는 도구 5가지, 항상 불러오는 skill, 기억·자동 skill 수정 끄기, 강제 push 같은 명령 차단)은 이유와 함께 [hermes/blacksmith/config.json](hermes/blacksmith/config.json)에 있고 `python -m productforge.blacksmith check|apply`로 확인·적용합니다.

## `hc` 대화형 창과 재실행 전 대조(reconcile-before-launch)

ProductForge는 headless 출력 모드 대신 모든 모델 역할을 [역할별 실행기](config/executors.json)가 만든 명령으로 대화형 `hc` 창에 띄워 실행합니다([hc_client.py](src/productforge/hc_client.py)). 창을 띄우기 직전에 그 역할의 안내문과 harness 파일을 먼저 씁니다.

1. **결정적 창 이름**: `(workflow_id, node, round)` 조합에서 최대 32자(`[a-z0-9_-]`)의 결정적 창 이름을 만듭니다(길거나 특수문자가 있으면 SHA-256 앞 8자리로 축약).
2. **프롬프트 파일 기록**: 전체 지시문은 `States/Operations/productforge/runs/<workflow_id>/prompts/<node>_r<round>.md`에 파일로 저장합니다.
3. **실행 전 대조(reconcile-before-launch)**: 창을 띄우기 전에 반드시 현재 상태를 확인합니다.
   - 이미 스키마 검증을 통과한 결과 JSON 파일(`results/<node>_r<round>.json`)이 있으면 새 창을 띄우지 않고 기존 창만 정리한 뒤 그 결과를 그대로 채택합니다.
   - 같은 이름의 창이 이미 `live` 상태이면 새 창을 띄우지 않고 그 창에 다시 붙어(`Reconcile reattach`) 완료를 기다립니다(아직 턴이 시작되지 않았고 결과 파일도 없을 때만 트리거 문장을 보냄).
   - 둘 다 아니면 끝난 옛 창(`finished`)과 유효하지 않은 이전 결과 파일을 치운 뒤 `hc run --bg --no-notify --outlive-parent --name <name> --cwd <cwd> -- <cmd>`로 새 창을 띄우고 `launches.jsonl`에 기록합니다.
4. **대기와 Heartbeat**: 창이 준비되면 한 줄 트리거를 보내고, `hc wait --timeout 20` 루프로 대기하면서 Temporal Activity heartbeat를 보냅니다(`heartbeat_timeout` 35초). 화면 텍스트를 긁어 상태를 추측하지 않으며 `hc get --json`의 구조화 상태(`{app, state, kind, msg}`)만 신뢰합니다. `status.state == "blocked"`일 때만 화면을 읽어 작업 공간 신뢰 대화상자 여부를 판별합니다.
5. **결과 파일 검증과 정리**: 모델이 결과 파일에 JSON 하나를 쓰면 [schemas.py](src/productforge/schemas.py)로 검증합니다. 형식이 틀리면 같은 창에 최대 1회 교정 프롬프트를 보내고, 그래도 실패하면 창을 정리한 뒤 Activity 오류를 냅니다. 유효한 결과를 받으면 `hc kill`과 `hc rm`으로 창을 정리합니다.

## State 경로와 Outbox

ProductForge가 소유한 모든 실행 상태와 알림 기록은 `States/Operations/productforge/` 아래에 모입니다([config.py](src/productforge/config.py)). 명세 저장소(`Vaults/Specs`)나 재구성 가능한 가상환경(`Runtimes/productforge/.venv`)과 분리되어 있습니다.

| 경로 (`States/Operations/productforge/` 기준) | 역할 |
|---|---|
| `runs/<workflow_id>/prompts/` | 노드별 전체 프롬프트 파일 (`<node>_r<round>.md`) |
| `runs/<workflow_id>/results/` | 스키마 검증을 통과한 노드 결과 JSON (`<node>_r<round>.json`) |
| `runs/<workflow_id>/launches.jsonl` | `hc` 창 기동 이력(창 이름·시도 횟수·역할·명령·작업 디렉터리) |
| `runs/<workflow_id>/evidence/` | 구현 구간 `AC`별 명령 실행 증거(`<AC>.json`) |
| `plans/<project>/s<segment>.json` | Manager가 작성·검증한 구현 구간 `DispatchPlan` |
| `lanes/<uuid>.json` | System 1 변경 경로 분류 요청 본문 기록 |
| `outbox.jsonl` | 모든 알림의 발송 의도(`intent`)와 결과(`outcome`)를 기록하는 영속 대기열 |
| `notify.json` | ProductForge Discord 채널 ID 경로 설정(파일 권한 `0600`) |
| `typesafe.json` | TypeSafe System One API 키 파일(파일 권한 `0600`) |
| `worker.log` | `pf-worker` 프로세스 로그 |

## 한국어 템플릿 Discord 알림과 시작 알림 음소거

모든 노드 시작·종료와 워크플로 종료는 독립된 `notify` Activity를 거칩니다([notify.py](src/productforge/notify.py), [notice_templates.py](src/productforge/notice_templates.py)).

- **고정 한국어 템플릿**: 표시 문구는 모두 [알림 문구](config/notice-templates.ko.json)에 있으며 코드는 값만 채웁니다. `<node>.<phase>.<status>` → `<node>.<phase>` → `default` 순서로 템플릿을 찾고, Temporal 시각으로 계산한 경과 시간(`1분 미만`, `N분`, `N시간 M분`), 진행 막대(`▰`/`▱`), 라운드·단계 수치를 채웁니다.
- **노드 자체 한국어 요약**: 별도 번역 모델을 두지 않고, 기존 모델 노드가 결과 JSON의 `summary` 필드에 한국어 1–2문장(200자 이하, 한글 포함 검증)을 직접 작성해 종료 알림에 함께 표시합니다.
- **시작 알림 음소거(`muted`)**: `config/notice-templates.ko.json`의 `muted` 목록(기본값: 모든 `*.start` 이벤트)에 들어 있는 이벤트는 `outbox.jsonl`에 `outcome: "muted"`로 기록만 남기고 Discord로 보내지 않습니다.
- **중복 방지와 권한 경계**: 봇 토큰은 Host(`States/System/Notify/bots/productforge.json`)가, 채널 경로는 ProductForge(`notify.json`)가 따로 소유합니다. 발송은 `Runtimes/Notify-runtime/notify.py send`에 결정적 `notice_id`(`<workflow_id>:<node_key>:<round>:<phase>`)를 멱등성 키로 넘겨 수행하며, 이미 `outbox.jsonl`에 `delivered`가 있으면 재전송하지 않습니다. Discord 알림은 상태 보고와 링크 전달 전용이며 어떤 제어 기능도 제공하지 않습니다.

## System 1(TypeSafe Jev) 키 보관과 사용 범위

System 1은 [역할별 실행기](config/executors.json)의 `system1` 항목(`jev-1.14.0`)으로 고정되어 있으며, blacksmith가 변경 요청의 경로를 제안할 때 부르는 도구([lanes.py](src/productforge/lanes.py))에서만 쓰입니다. 보내는 내용은 요청 문장, 요구사항 제목, 인용된 인수 기준뿐이며 대상 프로그램의 출력은 보내지 않습니다. 텍스트를 생성하지 않고, 그래프 안에서 돌지 않으며, 제출 조건(게이트)도 결정하지 않습니다.

- **키 위치와 권한**: API 키는 오직 `States/Operations/productforge/typesafe.json`(`{"api_key": "<key>"}`, 파일 모드 `0600`, 상위 디렉터리 `0700`)에만 보관합니다([system_one.py](src/productforge/system_one.py)). 환경 변수 파일, Git 추적 파일, 로그, 알림, 보고서에는 절대 남기지 않습니다.
- **입력과 확인**: 소유자가 `hc` 창에서 `python -m productforge.system_one set-key`를 실행해 숨김 프롬프트(`getpass`)로 직접 입력하며, `python -m productforge.system_one check`는 질문 요청을 보내지 않고 모델 목록 조회로 키 인증만 확인합니다.

## Worker가 중단되면 무엇이 살아남는가

- **살아남는 것**:
  - 모든 모델 창은 `--outlive-parent`로 실행되므로 `pf-worker`가 강제 종료되어도 실행 중인 모델 창과 작업 중인 worktree 파일은 그대로 남습니다.
  - Temporal 서버(PostgreSQL)의 워크플로 이력과 `States/Operations/productforge/`의 결과 파일·`outbox.jsonl`은 그대로 유지됩니다.
- **재시작 후 복구 방식**:
  - `pf-worker`를 다시 띄우면 Temporal이 이력을 재생해 이미 끝난 노드는 다시 실행하지 않습니다.
  - 중단 당시 실행 중이던 Activity는 재시도 시 `reconcile-before-launch`를 거쳐, 결과 파일이 이미 완성되었으면 그대로 채택하고 창이 아직 작업 중이면 그 창에 다시 붙어 완료를 기다립니다.
  - 알림은 `outbox.jsonl`의 `delivered` 기록과 Discord 멱등성 키로 중복 발송을 막습니다.
- **확인된 범위와 미실행 범위**: Worker 강제 종료 후 실행 중인 `revise` 창에 다시 붙어 중복 창·중복 알림 없이 완료하는 동작은 2026-11-30 라이브 실행에서 관찰되었습니다([명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md)). Host Temporal 서비스 재시작 복구도 현재 ProductForge 코드로 확인했습니다([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)). 실패한 단계는 `temporal workflow reset`으로 그 직전부터 다시 실행해, 이미 끝난 작업 창을 되풀이하지 않았습니다.

## 구현 근거

- [Worker 진입점](src/productforge/worker.py), [Workflow 정의](src/productforge/workflows.py), [실행 환경 고정값](config/runtime-binding.json), [경로·설정 로더](src/productforge/config.py)
- [대화형 hc 클라이언트·대조 로직](src/productforge/hc_client.py), [결과 스키마 검증](src/productforge/schemas.py), [역할별 실행기](config/executors.json)
- [알림 Outbox·발송](src/productforge/notify.py), [한국어 템플릿 렌더러](src/productforge/notice_templates.py), [알림 문구](config/notice-templates.ko.json), [System 1 키·클라이언트](src/productforge/system_one.py)
- 런타임 운영 skill(`productforge-runtime` skill), [동작 명세](SPEC.md), [기반 준비 결과](docs/evidence/2026-11-30-foundation.md), [명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md), [[build-loop]], [[status]]
