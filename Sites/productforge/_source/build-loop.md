# 구현 루프

> [!note] 현재 방식(revision 1) 설명
> 이 페이지의 구현 루프는 개편 뒤에도 거의 그대로지만, 작업 재개 방식과 알림, 변경 분류는 지금 실행되는 **revision 1** 기준입니다. 아직 구현하지 않은 개편(revision 2) 계획은 [[redesign|개편 계획]]에 있습니다.

구현 루프(`BUILD` 모드)는 사람이 승인한 명세 커밋(`Specs@<40자리 SHA>`)을 실제 코드 변경과 검증 증거로 바꾸는 단계입니다. Manager(`blacksmith`)가 코드를 직접 쓰지 않고 작업 분배 계획(`DispatchPlan`)을 데이터로 작성하면, Temporal의 `BuildSegmentWorkflow`가 등록된 `build_segment` 그래프를 실행해 구현·통합·점검·검토·인수 기준 평가를 차례로 마칩니다.

> [!status] 구현·관찰 범위
> `build_segment` 그래프, `DispatchPlan` 검증, 인수 기준 파싱·평가, 관련 워크플로와 Activity는 구현되어 있고, 2026-12-01 시험용 외부 저장소(`wc-lite`)에서 **실제 모델 창으로 두 구간을 실행**했습니다. 작업 2개짜리 구간은 실제 결함을 찾아 `remaining_work`로 끝났고, 작업 1개짜리 경로 0 구간은 전체 검토 없이 인수 기준 14개를 모두 충족해 `pass`로 끝났습니다([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)). 실제 프로젝트에서 구현 PR까지 낸 기록은 아직 없습니다.

## 구현 쪽에서 본 변경 경로(Lane 0–3)

승인된 명세가 있는 프로젝트에 새 요청이 들어오면 [[flow]]에서 설명한 대로 System 1(`productforge.lanes`)과 사용자 확인을 거쳐 경로를 정합니다. 구현 단계는 이 경로에 따라 다르게 진입합니다.

| 경로 | 진입 조건 | 구현 계획과 실행 특징 |
|---|---|---|
| Lane 0 (명세 불변) | 기존 인수 기준(`AC`)이 원하는 동작을 이미 정의(버그 수정)하거나, 관찰 가능한 동작이 바뀌지 않음(리팩터·의존성) | 명세 수정·재승인 없이 승인된 `Specs@<sha>`에서 바로 `BUILD` 시작. 보통 작업 1개(`max_parallel: 1`)로 구성해 거시 검토를 생략하고, 기존 `REQ`/`AC`에 대한 점검과 작업별 검토·평가만 수행. 명세 결함이나 기준 누락이 드러나면 임의로 기준을 만들지 않고 `needs_spec`으로 빠져나감 |
| Lane 1 (소규모 명세 변경) | 기존 요구사항 안에서 인수 기준 몇 개만 추가·변경 | `CR-<n>.md`의 소규모 명세 변경 PR이 사람 승인을 받은 뒤 `BUILD` 진입. 단일 작업 계획이면 Lane 0과 마찬가지로 거시 검토 생략 |
| Lane 2 (기능 추가) | 새 요구사항이 필요함 | 해당 절의 명세 보완·거시 검토와 사람 승인을 거친 뒤 `BUILD` 진입. 여러 작업으로 나누어 범위와 의존 관계를 명시하고 거시 검토 포함 |
| Lane 3 (신규·전면 개편) | 새 프로젝트이거나 전체 목적·요구사항 대부분을 개편 | L0–L2 전체 명세와 방향 잡기(`STEER`), 사람 승인을 마친 뒤 여러 구간(`segment`)에 걸쳐 구현 |

## 작업 분배 계획(DispatchPlan)

Manager는 구현을 시작하기 전에 `States/Operations/productforge/plans/<project>/s<segment>.json`에 `DispatchPlan` JSON을 쓰고 `python -m productforge.plan check`로 검사합니다([plan.py](src/productforge/plan.py), `productforge-build` skill). 계획이 검사를 통과하지 못하면 워크플로를 시작하지 않습니다.

- **고정값과 범위**: 40자리 커밋 해시가 든 `spec`(`Specs@<sha>`), `project`, `lane`(0–3), 양의 정수 `segment`, 동시 실행 상한 `max_parallel`(1–4), 선택 항목인 상대 `path`(점검 시 `PATH` 앞에 추가할 디렉터리)와 전체 `check` 명령을 담습니다.
- **작업 목록(`tasks`)**: 각 작업은 고유한 `id`(`T<n>`), 자연어 목표 `goal`, 인용 요구사항 `req`(`REQ-<n>`), 인용 인수 기준 `ac`(`AC-<n>-<m>`, 반드시 같은 작업의 `req`에 속해야 함), 편집 허용 경로 `scope`(상대 경로, 디렉터리는 `/`로 끝남), 등록된 대화형 실행기 `executor`(`pi-worker-low`, `pi-worker-medium`, `pi-worker-high` 중 하나), 선행 작업 목록 `depends_on`, 필수 점검 명령 `check`를 가집니다.
- **비순환 의존성 검사**: `depends_on`은 같은 계획 안의 작업만 가리킬 수 있으며 순환 의존성이 있으면 거절됩니다.

## 구현 구간(`build_segment`)의 흐름

{{svg:build-segment}}

위 그림은 `BuildSegmentWorkflow`가 실행하는 `build_segment` 그래프의 7단계와 종료 분기를 보여 줍니다([build_graph.py](src/productforge/build_graph.py), [build_activities.py](src/productforge/build_activities.py)). 작업이 2개 이상이면 6단계(거시 검토 포함), 작업이 1개뿐이면 5단계(거시 검토 생략)로 진행 막대가 계산됩니다.

1. **`prepare` (준비·고정)**: `DispatchPlan`과 대상 저장소 정보(`target`)를 다시 검증하고, `git show`로 불변 커밋 `Specs@<sha>`에서 인용된 인수 기준을 직접 읽습니다([acceptance.py](src/productforge/acceptance.py)). 통합 worktree가 기대한 브랜치에 있는지 확인한 뒤 기준 커밋(`base_commit`)을 기록합니다. 계획·대상·인수 기준에 오류가 있으면 재시도 없이 즉시 실패합니다.
2. **`workers` (작업자 실행)**: 워크플로가 `ready_tasks`로 의존성이 끝난 작업을 `max_parallel` 한도 안에서 결정적으로 골라 `run_worker_task` Activity를 병렬로 실행합니다. 각 작업은 전용 브랜치와 작업 worktree를 받아 계획이 정한 구현 역할(`build_light`·`build_standard`·`build_complex`)의 대화형 창에서 코드를 작성하고 점검 명령을 돌린 뒤 커밋합니다. 종료 후 `verify_task_branch`가 실제 커밋 존재 여부와 허용 `scope` 밖 파일 수정 여부를 검사합니다. 작업 중 하나라도 `needs_spec`을 반환하면 새 작업을 더 띄우지 않고 종료 분기(`route`)로 이동합니다.
3. **`integrate` (통합)**: 완료된 작업 브랜치들을 의존 순서(위상 정렬)대로 통합 worktree에 `--no-ff` 병합합니다. 충돌이 나면 병합 진행 상태를 유지한 채 `build_standard` 창을 띄워 충돌을 해결하게 합니다. 해결할 수 없거나 병합이 깨끗하게 끝나지 않으면 `git merge --abort`로 되돌리고 `remaining_work`로 종료합니다. 충돌 해결 중 명세 모순이 발견되면 병합을 중단하고 `needs_spec`으로 분기합니다.
4. **`checks` (통합 점검)**: 통합 worktree에서 각 작업의 `check` 명령과 계획 전체의 `check` 명령을 순서대로 실행합니다. 계획의 `path` 항목은 worktree 내부 상대 경로만 허용되어 `PATH` 앞에 붙으며, 명령마다 120초 제한이 적용됩니다.
5. **`review` (작업별 검토)**: 작업마다 Sonnet 5.5(`build_review_light`, 고도 작업이면 Opus 5.5 `build_review_complex`)가 통합 worktree(읽기 전용)와 저장된 `.patch` diff, 점검 결과, 범위·커밋 위반 기록을 검토해 `pass` 또는 `fail`과 구체적 지적(`findings`)을 냅니다. 명세 결함이 보이면 `needs_spec`으로 중단합니다.
6. **`macro_review` (거시 검토 — 단일 작업 시 생략)**: 작업이 2개 이상일 때만 Opus 5.5(`build_review_complex`)가 `base_commit..integration_head` 전체 통합 diff와 작업별 요약·점검 결과를 보고 작업 간 일관성과 회귀를 검토합니다. **계획에 작업이 1개뿐이면 작업별 검토가 이미 전체 변경을 다루므로 이 단계를 건너뛰고 바로 `eval`로 이동합니다.**
7. **`eval` (인수 기준 평가)**: 인용된 모든 `AC`를 증거에 연결합니다.
   - 먼저 `evaluate_acceptance` Activity가 코드로 각 명령형 `AC`의 검증 명령을 통합 worktree에서 실행합니다(120초 제한, 시간 초과 시 프로세스 그룹 종료). 실행 결과와 출력 끝부분은 `States/Operations/productforge/runs/<workflow_id>/evidence/<AC>.json`에 저장합니다([evaluation.py](src/productforge/evaluation.py)).
   - 그다음 `run_eval_review` Activity가 Sonnet 5.5(`build_review_light`) 창을 열어, 인용된 **모든** `AC`를 요구사항 본문·기대 결과·증거 파일을 보고 `met`/`unmet`(또는 `needs_spec`)으로 판정합니다. 기록된 증거만으로 기대 결과의 일부(예: 한 줄에 이어 붙인 명령들의 중간 종료 코드)를 확인할 수 없으면 검증 명령을 통합 worktree에서 다시 실행할 수 있고, 실행한 내용을 남깁니다.
   - System 1(TypeSafe Jev)은 이 단계에 쓰지 않습니다. 대상 프로그램의 출력은 외부 판정 서비스로 보내지 않습니다.
8. **`route` (종료 판정)**: 워크플로가 결정적으로 최종 상태를 정합니다.
   - **`pass`**: 통합 성공, 모든 작업에 커밋 위반 없음, 모든 점검 명령 종료 코드 0, 작업별 검토와(해당 시) 거시 검토 모두 `pass`, 인용된 모든 `AC`가 `met`, 미해결 명세 질문 없음.
   - **`remaining_work`**: 위 조건 중 하나라도 남았을 때. 통합된 변경과 지적 사항은 버리지 않고 보존합니다.
   - **`needs_spec`**: 구현·통합·검토·평가 어느 단계에서든 명세 결함이나 모순으로 질문이 제기되었을 때.

## 구간 종료 뒤 Manager가 하는 일

워크플로는 원격 저장소에 `push`하거나 PR을 직접 열지 않으며, Manager도 PR을 승인하거나 병합하지 않습니다(`productforge-build` skill, [SPEC.md](SPEC.md)). 워크플로 결과를 회수한 Manager는 상태에 따라 다음 절차를 밟습니다.

- **`pass`일 때**: 증거 파일·범위 위반·질문 유무를 대조한 뒤 대상 저장소의 Git 절차로 구현 PR을 엽니다.
  - **AgentFabric Operation 대상**: `branch-flow` 절차에 따라 단위 테스트, 필요한 위키(`Sites/<id>`) 갱신, 스트림(`dev/<operation_id>`) 통합과 전체 검사(`make check`)를 마친 뒤 스트림을 푸시하고 `main`으로 향하는 PR을 엽니다.
  - **외부 저장소 대상**: `pf/<project>` 브랜치와 해당 저장소의 PR 규칙에 따라 구현 PR을 엽니다.
  - 모든 구현 PR 본문에는 **`Specs@<sha>`**, 관련 `REQ` ID, 점검 결과, 인수 기준 증거를 명시합니다. 이후 `PENDING` 상태로 사람의 GitHub 승인과 병합을 기다립니다. 병합이 관찰되면 대상 저장소를 동기화한 뒤, 별도의 `spec-git` 명세 PR로 구현 완료 상태와 구현 PR·커밋 증거를 기록합니다. 구간 통과나 열린 PR만으로는 구현 완료로 간주하지 않습니다.
- **`remaining_work`일 때**: 이미 통합된 작업과 지적·미충족 `AC`를 바탕으로 구간 번호를 하나 높인(`segment + 1`) 새 `DispatchPlan`을 작성해 같은 `Specs@<sha>`로 다음 구간을 실행합니다.
- **`needs_spec`일 때**: 부분 코드와 증거를 보존하고 영향을 받는 후속 구간은 열지 않습니다. 반환된 질문은 `spec-git` 절차로 `Vaults/Specs/<project>/questions/Q-<n>.md`에 커밋한 뒤 `INTERVIEW` 모드로 전환해 대화 창(`productforge-interview`)을 엽니다. 명세가 바뀌면 다시 `SPEC`과 사람 승인을 거쳐 새 `Specs@<sha>`로 구현을 재개합니다.

## 구현 근거

- [구현 구간 그래프·분기](src/productforge/build_graph.py), [구현·통합·점검·검토 Activity](src/productforge/build_activities.py), [BuildSegmentWorkflow](src/productforge/workflows.py)
- [DispatchPlan 검증·스케줄러](src/productforge/plan.py), [불변 명세 AC 파서](src/productforge/acceptance.py), [명령 증거 수집](src/productforge/evaluation.py), [변경 경로 분류](src/productforge/lanes.py)
- 구현 절차 skill(`productforge-build` skill), [동작 명세](SPEC.md), [역할별 실행기](config/executors.json), [경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md), [[runtime]], [[status]]
