# 모드와 흐름

ProductForge는 "지금 무엇을 해야 하는가"를 에이전트의 대화 기억에 맡기지 않습니다. **명세 저장소(`Vaults/Specs`)의 기록, 프로젝트 브랜치 상태, GitHub 명세 PR 상태를 읽어 모드를 계산**하고, 사용자의 말은 라우터 표로 분류한 뒤 정해진 워크플로로 보냅니다([SPEC.md](SPEC.md), [modes.py](src/productforge/modes.py), [hermes/blacksmith/SOUL.md](hermes/blacksmith/SOUL.md)).

## 전체 단계

```text
(선택) Intake  →  Outline  →  Outline 검토  →  Cycle 반복  →  PENDING  →  APPROVED  →  BUILD
                    ^             |  수정          |
                    |_____________|                |
                    ^______ 큰 그림 수준 지적 ______|
```

Intake는 아이디어가 덜 익었을 때만 거칩니다. Outline 검토에서는 `spec/index.md`의 전체 개요를 출발점으로, `spec/choices.md`의 설계 선택과 `spec/contracts/index.md`의 공유 규칙, `spec/map.md`와 기능별 개요를 확인합니다(기존 `legacy`·`split` 구조는 각 레이아웃의 위치에서 읽습니다. 자세한 구조는 [[spec-docs]]). 수정 지시를 하면 Outline으로 돌아가고, 승인하면 Cycle이 시작됩니다.

Cycle은 상세 작성과 검증 대상을 따로 정하고, 기능별로 작성·수정·읽기 전용 검토를 마친 뒤 검증된 커밋만 합칩니다([[spec-loop]]). 수렴하면 PR이 검토 대기(`PENDING`)가 되고, 사람이 병합하면 `APPROVED`가 됩니다. `BUILD`는 사용자가 요청해야 시작합니다.

## 모드 파생 규칙

모드 판정은 `python -m productforge.modes`가 읽기 전용으로 수행합니다([modes.py](src/productforge/modes.py), `productforge-mode` skill). 위에서부터 순서대로 검사합니다. `STATUS.md`는 사람이 읽는 파생 요약이며 판정 입력이 아닙니다.

| 순서 | 모드 | 파생 조건 | 다음 행동 |
|---|---|---|---|
| 1 | `PARKED` | 가장 최근의 보류·재개 지시가 보류. 그 뒤에 새 주기 기록이나 PR 병합이 있으면 해제 | 재개를 요청하거나 다른 프로젝트로 전환 |
| 2 | `INTERVIEW` | 열려 있는 차단 질문이 있음 | `blacksmith`가 직접 인터뷰 |
| 3 | `PENDING` | 명세 PR이 검토 대기(초안 아님)로 열려 있고, 반영 전 개요 수정 지시나 대기 중인 조정이 없음 | 사람의 승인·병합을 기다림. 모델 호출 없음 |
| 4 | `BUILD` | 코드가 자동으로 판정하지 않음. `APPROVED`에서 사용자가 구현을 요청했을 때만 | 구현 루프([[build-loop]]) |
| 5 | `APPROVED` | 명세 PR이 병합됨, 반영 전 지시·조정 없음 | 구현 요청이나 변경 요청을 기다림 |
| 6 | `OUTLINE_REVIEW` | 개요(`spec/index.md`)는 있는데 지금 개요의 승인이 없거나, 승인 뒤에 새 수정 지시가 있거나, 최근 주기가 큰 그림 수준 문제로 멈춤 | 사용자 검토. 확정한 수정 지시가 있으면 개요 라운드 제안 |
| 7 | `READY` | 최근 주기가 지금의 명세 내용에서 수렴함 | 초안 PR을 검토 대기로 변경 |
| 8 | `HALTED` | 최근 주기가 진전 없음·주기 예산 소진·실행 오류로 멈춤 | 보고하고 사용자의 지시를 기다림 |
| 9 | `CYCLE` | 개요가 승인됐고 아직 주기가 없거나, 최근 주기가 계속이거나, 대기 중인 조정이 있음 | 주기 실행 |
| 10 | `INTAKE` | 아직 개요가 없음 | 필요하면 정리 대화, 아니면 개요 작성 제안 |

승인 이후에 기록한 `outline_revise` 지시는 이미 개요에 반영했더라도 새 승인이 필요합니다. 주기의 제출 조건 검사도 같은 규칙으로 승인 기록을 확인합니다.

두 가지 경우는 `CYCLE`로 돌아갑니다. 수렴한 뒤 `spec/` 내용이 바뀌었을 때, 그리고 질문 때문에 멈춘 주기의 질문이 모두 닫혔을 때입니다. 이전 방식의 기록(`levels/`, `steering/`)만 있고 새 개요가 없는 프로젝트는 PR 상태를 먼저 보고, 해당이 없으면 `INTAKE`로 판정하면서 그 이유를 알려 줍니다.

- **안전한 경계**: 실행 중인 워크플로는 끝난 뒤에 모드를 바꿉니다.
- **추측하지 않기**: 기록 형식이 틀리거나 PR 정보를 확인할 수 없으면 모드를 지어내지 않고 오류로 멈춥니다.

## 라우터: 사용자의 말을 어디로 보내나

`blacksmith`는 요청을 분류해 근거를 한 줄로 말합니다. 명세 후속 작업은 수정할 절·REQ/AC와 검토만 할 기능을 구분해 제안합니다. 사용자가 그 범위의 실행을 이미 명시적으로 승인했다면 같은 확인을 반복하지 않습니다. 초기 명세의 전체 주기는 승인된 범위에서만 자동으로 이어갑니다(`productforge-mode` skill).

| 입력의 종류 | 근거 | `blacksmith`의 행동 |
|---|---|---|
| 익어 가는 아이디어 | 근거나 참고 자료가 부족 | 대화하며 `brief.md` 작성 |
| 개요 시작 | `brief.md`나 충분한 출처가 있고 개요가 없음 | 개요 워크플로 제안 |
| 개요 수정 | 개요 미승인, 또는 큰 그림 수준의 변경 | 원문 기록 후 개요 라운드 제안 |
| 개요 승인 | 분명한 승인 표현 | 승인 기록 후 첫 주기 또는 승인한 범위의 후속 주기 시작 |
| 조정 | 주기 중의 세부 요청, 또는 `HALTED` 뒤의 주기 예산 추가 | 대기 지시로 기록해 다음 상세 작성에 반영 |
| 질문에 대한 답 | 열린 차단 질문 | 직접 인터뷰해 질문 파일과 결정 기록에 반영 |
| 현황·설명 | 정보 요청 | 기록을 읽고 답함. 아무것도 실행하지 않음 |
| 승인된 명세의 변경 | 명세 PR 병합 뒤의 요청 | 아래 세 단계로 분류 |
| 구현 요청 | 확인된 `Specs@<sha>`와 명시적 요청 | 구현 루프 |
| 보류·재개 | 프로젝트 전환 | 아래 "보류와 재개" |

### 사용자의 말을 남기는 기록

`blacksmith`가 쓰는 것은 **사용자가 한 말의 기록**뿐입니다: `brief.md`, `directions/D-<n>.md`, 질문의 답과 결정 기록(`decisions/ADR-<n>.md`). 지시 기록은 사용자 원문(`## User words`)과 충실한 정리(`## Directives`, `D1`, `D2` …)로 나뉩니다([specs.py](src/productforge/specs.py), `productforge-interview` skill).

| 종류(`kind`) | 상태(`status`) | 뜻 |
|---|---|---|
| `outline_revise` | `draft`, `confirmed`, `applied` | 대화 중, 확정, 개요에 반영됨 |
| `outline_approve` | `confirmed` | 지금 개요를 승인함(GitHub 승인이 아님) |
| `adjust` | `queued`, `applied` | 다음 상세 작성에 반영할 세부 요청, 반영됨 |
| `park`, `resume` | `confirmed` | 프로젝트 보류, 재개 |

`applied` 표시는 워크플로가 합니다. 기록을 쓸 때마다 `blacksmith`는 번호를 `productforge.specs next`로 받고, `productforge.specs check`로 검사하고, `STATUS.md`를 코드로 다시 만듭니다. 워크플로가 실행 중인 동안에는 명세 저장소에 쓰지 않고, 새 요청의 원문을 State에 맡아 두었다가 경계에서 기록합니다(`productforge-spec` skill).

## 승인된 명세를 바꾸는 세 단계

| 변경 수준 | 언제 | 진행 |
|---|---|---|
| 명세 변경 없음 (`none`) | 기존 수용 기준이 이미 원하는 동작을 정의(버그)하거나, 관찰 가능한 동작이 그대로(리팩터링·의존성) | 승인된 `Specs@<sha>`와 기존 기준을 인용해 바로 구현 |
| 세부 수준 (`detail`) | 기능 안의 동작·수용 기준이 바뀌고, 공통 약속·기능 목록·번호 구간·용어는 그대로 | 조정 지시를 남기고 수정·검토 범위를 확정해 주기 한 번 실행. 작은 단일 기능 결정은 [[spec-loop]]의 `micro` 경로 사용(단, 기존 요구사항을 `details/`로 분리하는 `adjust`는 예외적으로 비범위 지정 주기 실행, [[spec-docs]]) |
| 큰 그림 수준 (`outline`) | 새 기능, 구조 재설계, 계층형 레이아웃 이전, 공통 약속·용어·설계 선택·배경·기능 지도·번호 구간 변경 | 개요 수정 → 사용자 검토 → 주기 |

### System 1의 도움과 사용자 확인

분류 제안은 `python -m productforge.lanes classify`가 만듭니다. TypeSafe System One 모델 Jev(`jev-1.14.0`)에 "프로그램의 목적이나 요구사항 대부분을 바꾸는가", "새 요구사항이 필요한가", "관찰 가능한 동작이 바뀌는가", "기존 기준이 이미 정의하는가"를 묻고, 모델은 확률로 답합니다. 보내는 내용은 요청 문장, 요구사항 제목, 인용한 수용 기준입니다. 호출이 실패하면 오류를 보고하고 멈춥니다. [변경 수준 계산](src/productforge/lanes.py), [System 1 연결](src/productforge/system_one.py)

코드는 전체 목적이나 요구사항 대부분을 바꾸면 `outline`을 제안합니다. 그 조건에 해당하지 않으면 새 요구사항이 필요하거나 기존 기준에 없는 동작 변경에 `detail`을, 나머지에 `none`을 제안합니다. 출력의 `change_level`에 제안 값이 들어갑니다. `0.3`에서 `0.7` 사이(양 끝 포함)의 답을 어느 쪽으로 해석하느냐에 따라 제안이 달라지면, 가능한 가장 큰 수준과 `ask_user: true`를 반환합니다.

`ask_user` 값과 관계없이 **사용자의 한 줄 확정**을 받은 뒤 지시를 기록하거나 작업을 시작합니다. 명세가 바뀌면 GitHub에서 새 승인을 받습니다.

## 주기가 계속되거나 멈추는 규칙

주기의 마지막에 코드가 결정합니다([spec_v2_workflows.py](src/productforge/spec_v2_workflows.py)). 전체 작업 모드만 `continue`로 다음 주기를 시작할 수 있습니다. 범위를 지정한 후속 작업은 자동으로 이어가거나 확대하지 않습니다. 제출 조건이 남았다면 초안 상태를 유지하고 이유를 알립니다.

| 결정 | 조건 | 다음 모드 |
|---|---|---|
| `converged` | 모든 기능 통과, 통합 검토와 제출 조건이 지금의 명세 지문(`digest`)에서 통과, 전달된 조정 모두 반영 | `READY` |
| `stop` / `outline` | 기능별 상세 작성의 큰 그림 변경 제안이나 통합 검토의 큰 그림 수준 지적 | `OUTLINE_REVIEW` |
| `stop` / `question` | 답이 필요한 차단 질문 | `INTERVIEW` |
| `stop` / `no_progress` | 범위를 지정한 한 번의 실행 후 제출 조건이 남았거나, 전체 주기에서 새로 통과한 기능도 줄어든 지적도 없음 | `HALTED` 또는 처리를 기다리는 조정이 있으면 `CYCLE` |
| `stop` / `cycle_budget` | 현재 계열의 주기 수가 예산(기본 3)에 도달 | `HALTED` |

예산은 수렴 뒤, 새로운 개요 승인을 받은 뒤, 또는 대기 중인 `adjust`를 그 계열에서 **처음 시도할 때** 다시 셉니다. 사용자가 확인한 예산 연장도 조정으로 기록합니다. 일부만 반영된 조정은 대기 상태에 두고, 같은 조정을 다시 시도한다고 예산을 새로 주지는 않습니다. 지적을 넘겨받는 주기는 이 예산 규칙과 별도로 고릅니다([[spec-loop]]).

## 보류와 재개

- 프로젝트는 **한 번에 하나**만 진행합니다. 다른 프로젝트의 주기를 뒤에서 돌리지 않습니다.
- 전환은 실행 중인 워크플로가 없을 때만 합니다. 실행 중이면 기다리거나 사용자가 명시적으로 중단하도록 제안합니다.
- **보류**: 보류 지시를 기록하고 `STATUS.md`의 재개 지점을 갱신한 뒤, 새 대화(`/new`, `/clear`)를 열도록 안내합니다.
- **재개**: 파일과 `STATUS.md`를 읽고, 확인을 받아 재개 지시를 남긴 뒤 모드를 다시 파생합니다.

## 구현 근거

- 모드 파생: [modes.py](src/productforge/modes.py), 기록 형식: [specs.py](src/productforge/specs.py)
- 변경 수준 제안: [lanes.py](src/productforge/lanes.py), [system_one.py](src/productforge/system_one.py)
- 관리자 규칙: [hermes/blacksmith/SOUL.md](hermes/blacksmith/SOUL.md), `productforge-mode`·`productforge-interview`·`productforge-spec` skill, `spec-git` skill
- 계약: [SPEC.md](SPEC.md). 실제 실행 여부는 [[status]]
