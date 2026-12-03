# 모드와 흐름

> [!note] 현재 방식(revision 1) 설명
> 이 페이지의 모드, 명세 레벨, 변경 경로는 지금 실행되는 **revision 1**입니다. 아직 구현하지 않은 개편(revision 2) 계획은 [[redesign|개편 계획]]에 있습니다. [SPEC.md](SPEC.md)는 개편 목표를 기준으로 하므로 이 페이지의 설명과 다를 수 있습니다.

ProductForge는 "지금 무엇을 해야 하는가"를 에이전트의 대화 기억에 맡기지 않습니다. **명세 저장소(`Vaults/Specs`)의 파일과 GitHub PR 상태를 매번 읽어 모드를 계산**하고, 새 명세는 단계적으로 키우며, 이미 승인된 명세에 대한 변경 요청은 크기에 맞는 변경 경로(Lane)로 분류한 뒤 사용자 확인을 거쳐 실행합니다([SPEC.md](SPEC.md), [modes.py](src/productforge/modes.py), [lanes.py](src/productforge/lanes.py)).

## 전체 모드 흐름

{{svg:mode-flow}}

위 그림의 흐름을 문장으로 풀면 다음과 같습니다. `blacksmith`가 상태를 읽으면 가장 먼저 미응답 차단 질문이 있는지 확인해 **`INTERVIEW`**로 보냅니다. 차단 질문이 없고 명세 PR이 승인 없이 열려 있으면 **`PENDING`**에서 대기하고, 병합되어 있으면 **`APPROVED`**로 보고합니다. PR 단계가 아니라면 완료된 레벨 0·1 뒤에 최신 방향 지시가 없을 때 **`STEER`**로 넘겨 Dialogue 창만 열고, 그 밖에는 **`SPEC`**에서 해당 레벨의 `spec_round` 또는 거시 검토·PR 제출을 진행합니다. **`BUILD`**는 `APPROVED`에서 자동으로 넘어가지 않으며, 사용자가 승인된 명세 커밋을 지정해 구현을 요청할 때만 시작합니다. 구현 중 명세 결함이 발견되면 차단 질문을 남겨 다시 `INTERVIEW`와 `SPEC`으로 돌아갑니다.

## 6개 모드와 파생 규칙

모드 판정은 `python -m productforge.modes <project> --specs-root <PW> --pr-json <PR_JSON>`이 읽기 전용으로 수행합니다([modes.py](src/productforge/modes.py), `productforge-mode` skill). `STATUS.md`는 사람이 읽는 파생 요약일 뿐 실행 상태를 결정하는 입력으로 쓰지 않습니다.

`derive_mode()`는 아래 우선순위를 위에서부터 순서대로 검사합니다.

| 우선순위 | 모드 | 파생 조건 | 다음 동작(`next_action`)과 하는 일 |
|---|---|---|---|
| 1 | `INTERVIEW` | `<project>/questions/Q-<n>.md` 중 `blocking: true`이면서 `status: open`인 파일이 1개 이상 있음 | `dialogue` — Opus Dialogue 창을 열어 사용자와 직접 인터뷰하고, 합의된 답변을 질문 파일과 `decisions/ADR-<n>.md`에 기록합니다. |
| 2 | `PENDING` | 관측된 명세 PR이 `state: "open"`이고 `approved: false`임 | `wait_for_approval` — 아무 모델도 호출하지 않고 사람의 GitHub 승인을 무기한 기다립니다. |
| 3 | `APPROVED` | 관측된 명세 PR이 `state: "merged"`임 | `wait_for_build_request` — 승인 상태를 보고하고 대기합니다. 이 모드는 `BUILD`를 자동으로 시작하지 않습니다. |
| 4 | `STEER` | 가장 높은 단계 기록(`levels/L0.md` 또는 `L1.md`)의 `result`가 `ready`이고, 그 단계에 대해 `levels/L<n>.md`의 UTC `date`보다 더 최신인 `steering/S-<n>.md`가 없음 | `dialogue` — Dialogue 창의 방향 지시 경로만 열어 초안을 한국어로 설명하고 사용자 지시를 기다립니다. 다른 작업은 실행하지 않습니다. |
| 5 | `SPEC` | 위 조건에 모두 해당하지 않음 | 단계 기록이 없으면 레벨 0 `spec_round`, 레벨 2가 `ready`이거나 마지막 방향 지시(`S-<n>` 번호가 가장 큰 파일)의 `next`가 `finish`이면 `macro_review_and_pr`, `advance`이면 다음 레벨 `spec_round`, `repeat`이면 같은 레벨 `spec_round`를 선택합니다. |
| 별도 진입 | `BUILD` | `APPROVED` 상태에서 사용자가 정확한 40자리 승인 커밋(`Specs@<sha>`)을 지정해 구현을 요청함 | `productforge-build` 경로로 `build_segment` 구현 루프를 실행합니다([[build-loop]]). |

### 안전한 전환과 중단 규칙

- **안전 경계 대기**: 이미 돌고 있는 원자적 그래프(`spec_round` 등)는 현재 실행을 마친 뒤에 `INTERVIEW`나 `STEER`로 전환합니다.
- **오류 시 추측 금지(fail-closed)**: 질문·레벨·방향 지시 파일의 front matter가 규격과 다르거나, 프로젝트·하위 경로에 심볼릭 링크가 있거나, GitHub PR 정보를 읽을 수 없거나, 활성 프로젝트 PR이 여러 개인 경우에는 모드를 추측하지 않고 오류(`unknown`)로 멈춥니다([modes.py](src/productforge/modes.py), `productforge-mode` skill).
- **승인되었으나 미병합인 PR**: 명세 PR이 승인되었더라도 아직 병합되지 않았거나 구현 PR이 병합 대기 중이면, `blacksmith`는 중복 작업을 시작하지 않고 소유자 병합 대기를 보고합니다.

## 명세 단계(레벨 0~2)와 방향 지시 기록

새 아이디어는 먼저 **접수 인터뷰(intake)** 를 거칩니다. `blacksmith`는 사용자와 프로젝트 이름만 정하고, 아이디어 내용은 Opus 대화 창이 사용자와 직접 묻고 답하며 다듬습니다. 대화 창은 사용자의 핵심 발언(원문), 합의된 요약, 범위 밖, 열린 질문을 `States/Operations/productforge/briefs/<project>.md`에 남기고, 이 단계에서는 명세 저장소에 아무것도 쓰지 않습니다. 그다음 레벨 0이 시작됩니다(`productforge-interview` skill, [SPEC.md](SPEC.md)). 접수 인터뷰는 절차로 정의되어 있으며 아직 실제로 실행한 기록은 없습니다.

새 프로젝트(또는 경로 3의 대규모 재설계) 명세는 한 번에 세부 기준까지 쓰지 않고, **전체 프로젝트 문서 하나를 한 작성자가 3단계로 키웁니다**([SPEC.md](SPEC.md), `productforge-spec` skill).

| 레벨 | 이름 | 다루는 내용 | 해당 레벨의 검사 기준 |
|---|---|---|---|
| 0 | 골격(Skeleton) | 목표, 범위, 용어집, 주요 흐름, 요구사항 목록(제목과 한 줄 의도), 미결 사항 | 전체 일관성만 검사합니다. 수용 기준이나 검증 방법이 빠져 있어도 문제로 삼지 않습니다. |
| 1 | 동작(Behavior) | 요구사항별 기대 동작 | 빠진 흐름과 모순을 검사합니다. 수용 기준·검증 방법 부재로 실패 처리하지 않습니다. |
| 2 | 수용 기준(Acceptance) | `AC-<n>-<m>` 수용 기준, `Verify:` 검증 방법, 경계·예외 사례 | 정확한 `REQ`/`AC`/`Verify` 형식과 검증 가능성을 검사하며, 제출 조건 검사(readiness gate)가 적용됩니다. |

- **병렬 실행 제한**: 레벨 0~1은 전체 일관성을 위해 한 작성자가 전체 문서를 다룹니다. 병렬 `spec_round`는 레벨 2에서 골격 단계에 사용자가 합의한 섹션 경계·분리 파일 단위로만 허용됩니다. 아주 작은 새 프로젝트는 사용자가 명시하면 한 번에 레벨 2로 진행할 수 있습니다.
- **레벨 기록(`levels/L<n>.md`)**: 각 레벨의 `SpecRoundWorkflow`가 끝나면 워크플로가 `<project>/levels/L<n>.md`에 `level`, `result` (`ready` | `budget_exhausted` | `needs_human`), `digest` (`sha256:...`), `workflow_id`, UTC `date`를 커밋합니다([workflows.py](src/productforge/workflows.py), [activities.py](src/productforge/activities.py)).
- **방향 지시 기록(`steering/S-<n>.md`)**: 레벨 0 또는 1이 `ready`로 끝나면 모드가 `STEER`가 됩니다. `blacksmith`가 연 Opus Dialogue 창이 초안을 한국어로 설명하고 사용자 지시를 받아 `<project>/steering/S-<n>.md`를 커밋합니다(`productforge-interview` skill).
  - front matter에는 `level` (0~2), `next` (`advance` | `repeat` | `finish`), `recorded_by: dialogue`, 그리고 해당 레벨 기록보다 반드시 더 최신인 UTC `date`가 들어갑니다.
  - 본문은 두 섹션(`## User words`, `## Directives`)으로 고정됩니다. `## User words`에는 사용자가 말한 한국어 원문을 그대로 남기고, `## Directives`에는 `- D1: ...`, `- D2: ...` 형식으로 충실한 지시 목록을 적습니다.
  - 이후 모든 `spec_round`와 검토 노드는 프로젝트의 모든 방향 지시 기록을 입력으로 받으며, 라운드 검토자가 각 지시(`S-<n>/D<k>`)의 반영 여부를 검증합니다([[spec-loop]]).

## 변경 경로(Lane 0~3)와 System 1 분류

이미 승인된 명세가 있는 프로젝트에 수정·기능 추가 요청이 들어오면, 작업을 시작하기 전에 요청을 **4개 변경 경로(Lane 0~3)** 중 하나로 분류합니다([SPEC.md](SPEC.md), [lanes.py](src/productforge/lanes.py)).

| 경로 | 언제 선택하는가 | 진행 방식 |
|---|---|---|
| Lane 0 (명세 변경 없음) | 기존 수용 기준이 이미 원하는 동작을 정의하는 버그 수정이거나, 관찰 가능한 동작이 바뀌지 않는 리팩터링·의존성 갱신 | 명세 작업 없이 승인된 `Specs@<sha>`와 기존 `AC`를 인용해 `BUILD`로 진행합니다. 보통 단일 작업으로 실행하며 거시 검토를 생략합니다. |
| Lane 1 (작은 명세 변경) | 기존 요구사항 안에서 소수의 수용 기준을 추가하거나 수정 | `<project>/changes/CR-<n>.md`에 변경분만 담고 `SpecChangeWorkflow`로 작성 1회·검토 1회·제출 조건 검사만 수행합니다(이슈 루프·Opus 거시 검토 생략). 작은 명세 PR 승인 후 `BUILD`로 이어집니다. |
| Lane 2 (기능 추가) | 기존 요구사항이 다루지 않는 새 요구사항이 필요 | 영향받는 요구사항으로 범위를 제한해 레벨 1~2 `spec_round`와 변경·인접 구간 집중 거시 검토(`focus`)를 거친 뒤 명세 PR 승인 후 `BUILD`로 이어집니다. |
| Lane 3 (신규·대규모 재설계) | 프로그램의 전체 목적이나 요구사항 대부분을 바꾸는 변경 | 기존 승인 기록을 보존한 채 레벨 0부터 전체 단계와 방향 지시(`STEER`)를 거치는 새 명세 주기를 시작합니다. |

### System 1 질문과 코드 진리표

경로 제안은 `python -m productforge.lanes classify`가 수행합니다([lanes.py](src/productforge/lanes.py), [system_one.py](src/productforge/system_one.py)).

1. **입력 준비와 기록**: 승인된 `Specs@<sha>`에서 관련 요구사항(`REQ`)과 수용 기준(`AC`)을 읽고, 사용자의 요청 원문과 묶어 JSON 요청 본문을 만든 뒤 API 호출 직전에 `States/Operations/productforge/lanes/<uuid>.json`에 기록합니다.
2. **System 1 단일 호출**: TypeSafe System One 모델 Jev(`jev-1.14.0`)에 4개의 Noul 질문을 한 번에 보냅니다.
   - `large_redesign`: 프로그램의 전체 목적이나 요구사항 대부분을 바꾸는가?
   - `new_requirement`: 기존 요구사항이 다루지 않는 새 기능이 필요한가?
   - `behavior_changes`: 사용자가 관찰할 수 있는 동작이 바뀌는가?
   - `already_specified`: 기존 수용 기준이 요청한 동작을 이미 정의하고 있는가?
3. **코드 진리표 매핑**: 모델은 확률(`0 <= p <= 1`)만 돌려주고, 최종 경로 계산은 코드(`route_answers()`)가 맡습니다.
   - `p > 0.7`은 `yes`, `p < 0.3`은 `no`, `0.3 <= p <= 0.7`은 미확정(`unsettled`)으로 읽습니다.
   - 미확정 답변이 있으면 참·거짓 모든 조합을 진리표(`large_redesign → 3`, `new_requirement → 2`, `not behavior_changes → 0`, `already_specified → 0`, 그 외 `1`)에 대입해 후보 경로 집합을 만듭니다.
   - 후보가 둘 이상이면 추측으로 좁히지 않고 가능한 경로 중 더 큰 경로(`max(candidates)`)를 제안하며 `ask_user: true`를 반환합니다. API 호출이나 검증에 실패하면 추측 경로로 대체하지 않고 종료 코드 1로 실패합니다.

### 사용자의 한 줄 확정과 승격

- `blacksmith`는 제안된 경로와 한국어 사유를 사용자에게 보여 주고, `ask_user`가 `false`일 때도 항상 **사용자의 명시적인 한 줄 확정**(예: `lane 1로 진행`)을 기다립니다(`productforge-mode` skill).
- Lane 1 또는 2로 확정되면 `blacksmith`가 `<project>/changes/CR-<n>.md`(`lane`, `status: open`, `requirements`, `confirmed_by: user`, `## Request`, `## Lane`, 빈 `## Delta`)를 커밋한 뒤 해당 워크플로로 넘깁니다.
- 경로 확정은 명세 승인이 아닙니다. 명세가 바뀌는 Lane 1~3은 모두 사람의 GitHub 승인을 다시 받아야 하며, 실행 도중 실제 범위가 경로보다 크다는 사실이 드러나면(예: Lane 0 구현 중 명세 결함 발견) 상위 경로로 승격합니다.

## 구현과 실제 관찰 구분

- **실제 관찰됨**: `python -m productforge.lanes classify`로 4개 표본 요청을 TypeSafe API(`jev-1.14.0`)에 보내 경로 0·1 판정과 미확정 구간(`0.3–0.7`)에서의 상위 경로 제안·사용자 확인 요청 동작을 확인했습니다([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)).
- **시험 저장소에서 관찰됨**: 레벨 0 라운드가 `levels/L0.md`를 남기고 모드가 `STEER`로 바뀌는 것, 경로 1 변경이 범위 밖 모순을 질문으로 남겨 `INTERVIEW`로 가는 경우와 `ready_for_pr`까지 가는 경우를 확인했습니다([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)). 이때 사용자 확인은 시험용 사본에서 오케스트레이터가 대신했습니다.
- **아직 실행하지 않음**: Opus 대화 창에서 사용자가 실제로 방향을 지시하는 `STEER` 대화와, 실제 프로젝트에서 레벨 0→1→2를 끝까지 진행해 명세 PR을 여는 흐름([[status]]).

## 구현 근거

- 모드 파생과 레코드 파서: [modes.py](src/productforge/modes.py), [gate.py](src/productforge/gate.py)
- 변경 경로 분류와 System 1 클라이언트: [lanes.py](src/productforge/lanes.py), [system_one.py](src/productforge/system_one.py), [acceptance.py](src/productforge/acceptance.py)
- Manager 절차 스킬: `productforge-mode` skill, `productforge-interview` skill, `productforge-spec` skill, `spec-git` skill
- 설계 계약과 관찰 기록: [SPEC.md](SPEC.md), [경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)
