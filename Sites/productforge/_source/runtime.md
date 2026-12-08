# 실행 구조

ProductForge는 모델 호출, 반복 제어, 상태 기록, 알림 발송을 한 셸 스크립트에 섞지 않습니다. **반복·재시도·대기 이력은 Host Temporal이, 모델 실행은 `hc`의 대화형 창이, 명세와 사용자의 말은 명세 저장소가, 실행 기록과 알림 대기열은 `States/Operations/productforge/`가 맡습니다.**

> [!status] 구현·관찰 범위
> 새 기능별 명세 루프와 주기별 Discord 스레드는 소스와 모의 시험에 있습니다. 실제 모델 창으로 새 주기를 실행하거나, 새 주기별 스레드 규칙으로 실제 Discord에 알림을 보내고 토큰 사용량·처리 시간을 재는 일은 **아직 하지 않았습니다**([PROJECT_STATE.md](PROJECT_STATE.md)). 이전 설치에서 깨우기 대기 창과 Host의 Discord 스레드 전송(시작 메시지에 스레드 생성·재조회)을 따로 확인했지만, 새 루프나 새 주기별 스레드 동작을 실제 환경에서 검증한 것은 아닙니다([설치·깨우기 점검 기록](docs/evidence/2026-12-04-revision2-live-setup.md)).

## Host Temporal과 `temporalio-langgraph`

ProductForge는 호스트가 제공하는 공유 Temporal 서비스(`127.0.0.1:7233`)의 전용 네임스페이스 `productforge`(이력 보존 720시간)와 작업 큐 `productforge`를 씁니다. 버전은 [실행 환경 고정값](config/runtime-binding.json)에 고정되어 있습니다. 서비스는 평소 꺼 두고 작업할 때 켭니다(`productforge-runtime` skill).

- LangGraph `StateGraph`는 **메모리 체크포인터만** 쓰고, 영속 이력·반복·재시도·시간 제한은 Temporal이 맡습니다([config.py](src/productforge/config.py)).
- 분기와 상태 계산은 Workflow 안에서 결정적으로 실행하고, 모델 창 실행·Git·검사·알림 같은 바깥 효과는 Activity가 맡습니다. 명세 모델 Activity의 제한은 한 시도당 기본 3시간, heartbeat 35초, 최대 5회 시도입니다. BUILD는 기존 제한 시간 15분, heartbeat 35초, 최대 3회 시도를 유지합니다([SPEC.md](SPEC.md)).
- 관리자는 등록된 워크플로를 고르고 입력 데이터를 쓸 뿐, 실행 코드를 만들지 않습니다.

## 등록된 워크플로

Worker 프로세스 `python -m productforge.worker` 하나가 모두 실행합니다([worker.py](src/productforge/worker.py)). `hc`의 `pf-worker` 터미널에서 기계당 하나만 띄웁니다.

| 워크플로 | 그래프 | 워크플로 ID | 누가 시작하나 |
|---|---|---|---|
| `SpecOutlineWorkflow` | 없음 | `pf-<project>-outline-<round>` | `blacksmith` |
| `SpecCycleWorkflow` | 없음 | `pf-<project>-cycle-<n>` | `blacksmith` |
| `SpecFeatureWorkflow` | `spec_feature` | `<주기 ID>-f-<fid>` | 부모 주기만 |
| `BuildSegmentWorkflow` | `build_segment` | `pf-<project>-build-s<segment>` | `blacksmith` |

시작 전에는 같은 ID의 실행이 있는지 먼저 확인합니다. 실행 중이면 새로 만들지 않고, 실패한 실행은 보고하고 멈추며 몰래 다시 만들지 않습니다. 입력 JSON은 시작 전에 State에 보관합니다(`productforge-spec` skill). Worker는 소스가 바뀌어도 다시 띄우기 전에는 옛 코드를 실행합니다.

## 깨우기: 자식 창의 종료 메모

워크플로를 시작한 `blacksmith`는 결과를 계속 들여다보지 않습니다.

```text
blacksmith  ──시작──>  Temporal 워크플로
     |
     └── hc 자식 창: temporal workflow result ...   (--outlive-parent, --no-notify 없음)
                 워크플로가 끝나면 창이 종료
                          |
                    hc 종료 메모가 blacksmith의 입력으로 도착 → 다음 차례 시작
```

1. 워크플로를 시작하고 결과 대기 창을 자식으로 띄운 뒤, 보고하고 **차례를 끝냅니다**.
2. 워크플로가 끝나면 창이 종료되고 종료 메모가 `blacksmith`를 깨웁니다.
3. `blacksmith`는 메모를 지시나 증거가 아니라 **보고**로만 보고, Temporal 결과와 명세 저장소의 기록·커밋을 직접 읽어 한 번 수거합니다.
4. 결과에 따라 push·초안 PR 갱신, 다음 주기 시작, 검토 대기 전환, 보고를 합니다.

`hc wait` 반복이나 `sleep`으로 기다리지 않습니다. `/new`, `/clear`를 해도 같은 터미널이므로 메모는 도착합니다. 하드웨어 고장처럼 어쩔 수 없이 다시 켠 경우에만, 실행 중인 워크플로에 대기 창을 새로 붙이고 끝난 것은 한 번 수거합니다. 조작 실수로 인한 재시작은 범위 밖입니다([hermes/blacksmith/SOUL.md](hermes/blacksmith/SOUL.md), `productforge-mode` skill).

## 모델 창과 재실행 전 대조

모델 창은 깨우기 대기 창과 달리 알림 없이 띄우고, Activity가 결과를 수거합니다([hc_client.py](src/productforge/hc_client.py)).

1. **결정적 창 이름**: 워크플로 ID, 단계, 라운드로 만든 32자 이하 이름.
2. **지시문 파일**: `runs/<workflow_id>/prompts/`에 저장하고 창에는 한 줄만 보냅니다.
3. **실행 전 대조**: 형식에 맞는 결과 파일이 이미 있으면 채택하고, 같은 이름의 창이 살아 있으면 다시 붙고, 아니면 새로 띄웁니다(`hc run --bg --no-notify --outlive-parent`).
4. **대기**: `hc wait --timeout 20`을 반복하며 heartbeat를 보냅니다. 화면 글자를 긁어 상태를 추측하지 않습니다.
5. **결과 검증**은 창을 닫기 전에 합니다. 결과 형식을 검사하고, 개요는 선언한 파일도 확인합니다. 오류가 나면 창이 살아 있는 동안 한 번 교정을 요청합니다. 기능 창에서 나온 명세는 신뢰된 Activity가 검사한 뒤 별도의 Git 작업 폴더에 반영합니다([결과 형식](src/productforge/schemas.py), [기능 단계](src/productforge/spec_feature_nodes.py)).

## 기능 창의 작업 폴더와 동시 실행

Activity는 기능 루프의 단계마다 `workspace/<node>_r<n>/`를 준비해 그 폴더에서 모델 창을 시작합니다. 폴더에는 `work/`(계층형에서는 `index.md`·`requirements.md`·`details/<name>.md`를 담은 기능 폴더 전체, 기존 구조에서는 `work/<fid>.md`), 공유 계약·세부 계약(`ctx/contracts/`)·용어와 그 기능에 필요한 자료(`ctx/`, `background/` 제외), 지정한 경우 허용된 소스 근거(`source/`), 결과 폴더(`result/`)만 둡니다([[spec-docs]]). 지시문은 이 폴더 안에서만 읽고 쓰며 다른 기능, 명세 저장소, Git 이력은 열지 말라고 정합니다. 다른 기능이 모델 입력에 섞이지 않게 해 토큰 낭비를 줄이려는 것이지 보안 경계는 아닙니다. 실행기는 평소 설정과 인증을 그대로 씁니다([기능 단계](src/productforge/spec_feature_nodes.py)).

결과 파일 외에는 Detail·GPT가 `work/` 안의 자기 기능 문서만 편집하고(계층형에서는 허용된 이름의 파일 생성·수정·삭제 포함, 기존 구조에서는 `work/<fid>.md`만 허용), Sonnet은 편집하지 않도록 지시합니다. Activity는 `work/` 안에 허용된 기능 문서만 있는지, 검토 뒤에는 그 파일들이 바뀌지 않았는지 확인하며, 계층형에서는 `find_fix`와 `review`가 새로 생긴 개요 구조 오류도 함께 검사합니다. 이 검사에 어긋나면 범위 위반(`scope_violation`)으로 처리합니다. `ctx/`와 `source/`는 고치지 말라는 지시가 있지만 편집 여부는 검사하지 않으며, 그 복사본을 명세 저장소에 반영하지 않습니다. Activity는 작성 단계에서 검사에 통과한 기능 문서만 기능 브랜치에 옮겨 커밋합니다.

**동시 실행:** 한 주기에서 동시에 실행하는 기능 자식은 기본 4개이자 최대 4개(`max_parallel`, 이전 이력 재생 시에만 8개 유지)까지입니다. 명세 모델 창은 별도로 실행기별 슬롯(`max_panes`, 기본 Antigravity 4·pi 8·Claude Code 8)을 빌립니다. 슬롯 기본값은 소유자가 바꿀 수 있습니다. 다시 붙는 살아 있는 창도 슬롯을 차지하며, 빈 슬롯을 기다리는 동안에는 heartbeat를 보낼 뿐 검토 횟수를 쓰지 않습니다. Git 작업 폴더 생성·병합과 공용 기록 쓰기는 차례대로 처리합니다. BUILD는 기본 동시 2개(최대 4개)이며 명세 슬롯을 쓰지 않습니다([실행 설정](config/executors.json), [슬롯 관리](src/productforge/provider_slots.py), [동작 명세](SPEC.md)).

## 역할 배정과 skill 고정

어떤 역할을 어떤 harness·모델·effort가 맡고 어떤 skill을 쓰는지는 [config/executors.json](config/executors.json) 한 곳에만 있습니다([executors.py](src/productforge/executors.py)).

- **harness**: CLI 하나를 띄우는 방법(`antigravity`, `pi`, `claude`)입니다.
- **역할**: 실행자를 `<harness>:<모델 별칭>:<effort>`로 적고 쓰는 skill과 쓰지 않는 skill을 적습니다.
- **skill 고정**: 역할의 skill(`worker-skills/`)을 금지 목록과 함께 system prompt에 넣고 harness의 skill 탐색은 끕니다. worker는 저장소의 관리용 skill을 읽지 않습니다.
- **pi 지침 파일**: 명세·BUILD 모두 `--no-context-files`로 저장소 지침을 자동으로 읽지 않습니다. Git 작업 폴더에서 일할 때는 루트와 편집할 디렉터리의 `AGENTS.md`·`CLAUDE.md`를 직접 확인합니다. 기능별 창에는 지침 파일을 찾더라도 단계별 폴더 밖을 열지 말라고 지시합니다(`pf-worker` skill).
- **Claude 모델은 Claude Code로만** 실행합니다. 요금 청구 방식 때문입니다.
- **확인**: `python -m productforge.executors check`.

`blacksmith` 자신의 설정은 [hermes/blacksmith/config.json](hermes/blacksmith/config.json), 지침 원본은 [hermes/blacksmith/SOUL.md](hermes/blacksmith/SOUL.md)입니다. 설치본에 반영하는 일은 별도 절차(`blacksmith-profile` skill)이며, 원본을 바꾼 것만으로 실행 중인 설치본이 바뀌지 않습니다.

## State 경로

| 경로 (`States/Operations/productforge/` 기준) | 역할 |
|---|---|
| `runs/<workflow_id>/prompts/` | 워크플로 입력과 단계별 지시문, 실행 중에 맡아 둔 사용자의 말 |
| `runs/<workflow_id>/results/` | 검증한 단계 결과와 수거한 워크플로 결과 |
| `runs/<workflow_id>/launches.jsonl` | 창 기동 이력 |
| `runs/<workflow_id>/evidence/` | 구현 구간의 수용 기준 실행 증거 |
| `plans/<project>/s<segment>.json` | 구현 구간의 작업 계획 |
| `lanes/` | System 1 요청 본문 기록 |
| `outbox.jsonl` | 모든 알림의 발송 의도와 결과 |
| `notify.json` | 메인 채널 설정(`0600`) |
| `notify-threads.json` | 프로젝트·주기·기능별 스레드 ID(`0600`) |
| `provider-slots/` | 실행기별 슬롯 기록 |
| `source-maps/<project>/<fid>.json` | 기능별 기준 소스 근거 지도 |
| `typesafe.json` | System 1 API 키(`0600`) |
| `worker.log` | Worker 로그 |

명세와 이어 하기에 필요한 내용은 명세 저장소의 기록과 이 State에 남기며, 대화나 Temporal 이력에만 두지 않습니다. Temporal 이력은 720시간만 보존됩니다.

## Discord 알림: 메인 채널과 기능 스레드

모든 워크플로 알림은 독립된 `notify` Activity를 거칩니다([notify.py](src/productforge/notify.py), [notice_templates.py](src/productforge/notice_templates.py)). 문구는 [알림 문구](config/notice-templates.ko.json)가 소유하고 코드는 값만 넘깁니다.

| 위치 | 올라가는 내용 |
|---|---|
| 메인 채널 | 개요 작성, 주기의 기능 작업 착수(상세 작성 생략 포함)·병합·통합 검토·제출 조건·종료와 멈춘 이유, 구현 구간 알림, PR 링크, 보류·재개 |
| 기능 스레드 | 기능 루프의 단계 종료, 검토 횟수와 한도(기본 5회, `micro`는 1회), 통과·질문·범위 위반 |

- **스레드 만들기**: (프로젝트, 주기, 기능)마다 공개 스레드를 하나 만듭니다. 그 주기의 첫 전달 가능한 기능 알림이 올 때 메인 채널에 시작 메시지를 보내고 그 메시지에 스레드를 만듭니다. 같은 호스트에서 첫 발급이 겹치지 않도록 잠그고 ID를 `notify-threads.json`에 저장합니다.
- **같은 주기 재사용·새 주기 분리**: 같은 주기 안에서의 후속 알림과 재시도는 같은 시작 메시지·스레드 식별자로 이어받아 그 스레드를 다시 씁니다. 다음 주기가 시작되면 이전 주기 기록은 그대로 둔 채 새 시작 메시지와 새 스레드를 만듭니다.
- **대체 전송(fallback) 없음**: 스레드를 확정하지 못하거나, 주기(`cycle`)가 없거나 유효하지 않거나, 스레드 매핑 파일을 읽을 수 없으면 메인 채널이나 주기 없는 옛 매핑으로 대신 보내지 않고 실패(`not_delivered` 또는 `unconfigured`)를 `outbox.jsonl`에 남깁니다.
- **중복 방지**: 알림마다 고정 ID가 있고, 이미 전달한 ID는 다시 보내지 않습니다.
- **관리자 알림**: PR, 보류, 재개는 `python -m productforge.notify event`가 같은 대기열로 보냅니다.
- **시작 알림**: 단계 시작은 대부분 음소거(`muted`)로 기록만 합니다.
- **읽기 전용**: 알림 수신 확인은 사람의 결정이 아니며, Discord로는 아무것도 조작할 수 없습니다.

실제 스레드 발송에는 설치된 Host 알림 실행본이 스레드 기능을 갖추고, bot에 "Create Public Threads"와 "Send Messages in Threads" 권한이 있어야 합니다. 이 설정은 소유자가 합니다([SPEC.md](SPEC.md)). 이전 설치에서 Host 전송으로 스레드를 만들고 같은 스레드를 다시 찾는 동작을 확인한 적이 있지만, 위의 (프로젝트, 주기, 기능) 단위 스레드 생성·재시도·분리 동작은 `tests/test_notify.py`와 `tests/test_notice_templates.py`의 모의 시험까지만 확인했고 실제 Discord에서는 아직 실행하지 않았습니다([PROJECT_STATE.md](PROJECT_STATE.md)).

## System 1(TypeSafe Jev) 키와 범위

System 1은 [역할별 실행기](config/executors.json)의 `system1` 항목으로 고정되어 있고, 승인된 명세의 변경 수준을 제안하는 도구([lanes.py](src/productforge/lanes.py))에서만 씁니다. 그래프 안에서 돌지 않고, 게이트를 결정하지 않으며, 대상 프로그램의 출력을 받지 않습니다. 키는 `typesafe.json`(`0600`)에만 두고 소유자가 `python -m productforge.system_one set-key`의 숨김 입력으로 넣습니다([system_one.py](src/productforge/system_one.py)).

## 중단되면 무엇이 살아남는가

- 모델 창은 `--outlive-parent`라 Worker가 죽어도 남고, 명세 저장소의 커밋과 State의 결과 파일도 남습니다.
- Worker를 다시 띄우면 Temporal 이력으로 끝난 단계를 건너뛰고, 실행 중이던 Activity는 위의 대조를 거쳐 결과를 채택하거나 창에 다시 붙습니다.
- Temporal 서비스를 다시 켜면 저장된 이력에서 이어집니다.
- 기록이 가리키는 작업 폴더와 브랜치는 지우지 않습니다.

Worker 강제 종료와 Temporal 재시작 복구는 이전 방식의 워크플로로 관찰한 것이며([명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md), [경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)), 새 기능별 명세 루프의 복구를 확인한 것은 아닙니다.

## 구현 근거

- [Worker](src/productforge/worker.py), [실행 환경 고정값](config/runtime-binding.json), [설정 로더](src/productforge/config.py)
- [창 실행과 대조](src/productforge/hc_client.py), [결과 형식](src/productforge/schemas.py), [역할별 실행기](config/executors.json)
- [알림 발송](src/productforge/notify.py), [문구 렌더러](src/productforge/notice_templates.py), [알림 문구](config/notice-templates.ko.json)
- 절차: `productforge-runtime`·`productforge-spec` skill, 관련 페이지: [[spec-loop]], [[build-loop]], [[status]]
