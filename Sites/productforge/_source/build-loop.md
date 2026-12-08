# 구현 루프

구현 루프(`BUILD` 모드)는 사람이 승인한 명세 커밋(`Specs@<40자리 SHA>`)을 실제 코드 변경과 검증 증거로 바꾸는 단계입니다. Manager(`blacksmith`)가 코드를 직접 쓰지 않고 작업 분배 계획(`DispatchPlan`)을 데이터로 작성하면, Temporal의 `BuildSegmentWorkflow`가 등록된 `build_segment` 그래프를 실행해 구현·통합·점검·검토·인수 기준 평가를 차례로 마칩니다.

> [!status] 구현·관찰 범위
> `build_segment` 그래프, `DispatchPlan` 검증, 인수 기준 파싱·평가, 관련 워크플로와 Activity는 구현되어 있고, 이전 방식(revision 1) 때인 2026-12-01 시험용 외부 저장소(`wc-lite`)에서 **실제 모델 창으로 두 구간을 실행**했습니다. 작업 2개짜리 구간은 실제 결함을 찾아 `remaining_work`로 끝났고, 작업 1개짜리 명세 불변 구간은 전체 검토 없이 인수 기준 14개를 모두 충족해 `pass`로 끝났습니다([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)). revision 2에서 바뀐 깨우기, 알림, 변경 수준 방식으로는 **아직 실제로 실행하지 않았습니다**. 실제 프로젝트에서 구현 PR까지 낸 기록도 없습니다.

## revision 2에서 달라진 점

구현 그래프 자체는 거의 그대로이고, 시작과 끝을 둘러싼 세 가지가 달라졌습니다.

| 항목 | 지금 방식 |
|---|---|
| 기다리기 | `blacksmith`가 워크플로를 시작하고 결과 대기 창을 자식으로 띄운 뒤 차례를 끝냅니다. 창의 종료 메모로 깨어나 결과를 한 번 수거합니다([[runtime]]). |
| 알림 | 구간 알림은 메인 채널에 올라옵니다. 구현 PR을 연 뒤에는 `blacksmith`가 `python -m productforge.notify event`로 PR 링크 알림을 보냅니다. 알림 실패는 보고하되 구현 진행을 막지 않습니다([notify.py](src/productforge/notify.py)). |
| 변경 분류 | 승인된 명세의 변경 수준은 `none`, `detail`, `outline`입니다. 구현 계획에는 첫 구현을 뜻하는 `new`도 쓸 수 있습니다([[flow]]). |

## 변경 수준에서 본 구현 진입

승인된 명세가 있는 프로젝트에 새 요청이 들어오면 [[flow]]에서 설명한 대로 System 1의 제안([lanes.py](src/productforge/lanes.py))과 사용자 확인을 거쳐 변경 수준을 정합니다. 새 프로젝트의 첫 구현은 명세가 수렴해 승인·병합된 뒤에 시작합니다.

| 변경 수준 | 구현에 들어가기 전 | 구현 계획의 특징 |
|---|---|---|
| 명세 변경 없음 | 명세 수정·재승인 없이 승인된 `Specs@<sha>`에서 바로 시작 | 보통 작업 1개(`max_parallel: 1`)로 구성해 거시 검토를 생략하고, 기존 `REQ`/`AC`에 대한 점검·검토·평가를 수행. 명세 결함이나 기준 누락이 드러나면 임의로 기준을 만들지 않고 `needs_spec`으로 빠져나감 |
| 세부 수준 | 대상 기능을 지정해 주기를 진행하고 명세 PR을 사람이 새로 승인 | 새로 승인한 `Specs@<sha>`를 기준으로 작업을 나눔 |
| 큰 그림 수준 | 개요 수정, 사용자 검토, 주기를 거쳐 명세 PR을 사람이 새로 승인 | 범위가 크면 여러 작업과 여러 구간(`segment`)으로 나누고 의존 관계를 명시 |
| 새 명세 | 새 프로젝트의 명세 PR을 사람이 승인·병합하고 첫 구현을 요청 | 처음 승인한 `Specs@<sha>`에서 구현 범위를 계획 |

## 작업 분배 계획(DispatchPlan)

Manager는 구현을 시작하기 전에 `States/Operations/productforge/plans/<project>/s<segment>.json`에 `DispatchPlan` JSON을 쓰고 `python -m productforge.plan check`로 검사합니다([plan.py](src/productforge/plan.py), `productforge-build` skill). 계획이 검사를 통과하지 못하면 워크플로를 시작하지 않습니다.

- **고정값과 범위**를 담는 항목은 40자리 커밋 해시가 든 `spec`(`Specs@<sha>`), `project`, `change_level`, 양의 정수 `segment`, 동시 실행 상한 `max_parallel`(1–4)입니다. 점검 때 `PATH` 앞에 붙일 상대 디렉터리 `path`와 전체 `check` 명령도 넣을 수 있습니다.
- **변경 수준(`change_level`)**은 명세 변경이 없으면 `none`, 세부 변경 뒤에는 `detail`, 개요 변경 뒤에는 `outline`, 새로 승인한 명세의 첫 구현에는 `new`를 씁니다.
- **작업 목록(`tasks`)**: 각 작업은 고유한 `id`(`T<n>`), 자연어 목표 `goal`, 인용 요구사항 `req`(`REQ-<n>`), 인용 인수 기준 `ac`(`AC-<n>-<m>`, 반드시 같은 작업의 `req`에 속해야 함), 편집 허용 경로 `scope`(상대 경로, 디렉터리는 `/`로 끝남), 난이도에 맞는 구현 역할 `executor`(`build_light`, `build_standard`, `build_complex`), 선행 작업 목록 `depends_on`, 필수 점검 명령 `check`를 가집니다. 한 역할에 실행기가 둘이면 계획 순서대로 번갈아 배정하며, 선택 항목 `harness`로 하나를 지정할 수 있습니다.
- **비순환 의존성 검사**: `depends_on`은 같은 계획 안의 작업만 가리킬 수 있으며 순환 의존성이 있으면 거절됩니다.

## 구현 구간(`build_segment`)의 흐름

```text
prepare → workers → integrate → checks → review → macro_review → eval → route
                                                  (작업 1개면 생략)         |
                                          pass / remaining_work / needs_spec
```

위 그림은 `BuildSegmentWorkflow`가 실행하는 `build_segment` 그래프의 단계와 종료 분기를 보여 줍니다([build_graph.py](src/productforge/build_graph.py), [build_activities.py](src/productforge/build_activities.py)). 어느 단계에서든 명세 결함이 드러나면 종료 판정(`route`)으로 가고, 종료 상태는 `pass`, `remaining_work`, `needs_spec` 가운데 하나입니다. 작업이 2개 이상이면 6단계(거시 검토 포함), 1개뿐이면 5단계(거시 검토 생략)로 진행 막대가 계산됩니다.

1. **`prepare` (준비·고정)**: `DispatchPlan`과 대상 저장소 정보(`target`)를 다시 검증하고, `git show`로 불변 커밋 `Specs@<sha>`에서 인용된 인수 기준을 직접 읽습니다([acceptance.py](src/productforge/acceptance.py)). 계층형 명세에서는 `features/<fid>/requirements.md`의 인용된 `REQ` 절과 그 절에 연결된 `details/` 문서를 함께 읽어 작업·검토·평가 프롬프트에 전달합니다([[spec-docs]]). 통합 worktree가 기대한 브랜치에 있는지 확인한 뒤 기준 커밋(`base_commit`)을 기록합니다. 계획·대상·인수 기준에 오류가 있으면 재시도 없이 즉시 실패합니다.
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

Manager는 구현 워크플로(`pf-<project>-build-s<segment>`)를 시작하면 결과 대기 창을 띄우고 차례를 끝냅니다. `hc wait` 반복으로 지켜보지 않습니다. 창의 종료 메모로 깨어나면 메모를 보고로만 취급하고, Temporal 결과, 통합 커밋, 점검과 증거 파일을 직접 대조합니다. 워크플로는 원격 저장소에 `push`하거나 PR을 직접 열지 않으며, Manager도 PR을 승인하거나 병합하지 않습니다(`productforge-build` skill, [SPEC.md](SPEC.md)). 그다음 상태에 따라 절차를 밟습니다.

- **`pass`일 때**: 증거 파일·범위 위반·질문 유무를 대조한 뒤 대상 저장소의 Git 절차로 구현 PR을 엽니다.
  - **AgentFabric Operation 대상**: `branch-flow` 절차에 따라 단위 테스트, 필요한 위키(`Sites/<id>`) 갱신, 스트림(`dev/<operation_id>`) 통합과 전체 검사(`make check`)를 마친 뒤 스트림을 푸시하고 `main`으로 향하는 PR을 엽니다.
  - **외부 저장소 대상**: `pf/<project>` 브랜치와 해당 저장소의 PR 규칙에 따라 구현 PR을 엽니다.
  - 모든 구현 PR 본문에는 **`Specs@<sha>`**, 관련 `REQ` ID, 점검 결과, 인수 기준 증거를 명시하고, PR 링크 알림을 보냅니다. 이후 사람의 GitHub 승인과 병합을 기다립니다. 병합이 관찰되면 대상 저장소를 동기화한 뒤, 구현 완료 상태와 구현 PR·커밋 증거는 별도의 명세 PR로 남깁니다. 구간 통과나 열린 PR만으로는 구현 완료로 간주하지 않습니다.
- **`remaining_work`일 때**: 이미 통합된 작업과 지적·미충족 `AC`를 바탕으로 구간 번호를 하나 높인(`segment + 1`) 새 `DispatchPlan`을 작성해 같은 `Specs@<sha>`로 다음 구간을 실행합니다.
- **`needs_spec`일 때**: 부분 코드와 증거를 보존하고 영향을 받는 후속 구간은 열지 않습니다. 반환된 질문은 `spec-git` 절차로 `Vaults/Specs/<project>/questions/Q-<n>.md`에 커밋한 뒤 `INTERVIEW` 모드가 되어 `blacksmith`가 사용자와 직접 이야기합니다(`productforge-interview` skill). 답은 세부 수준이나 큰 그림 수준의 명세 변경으로 이어지고, 새 사람 승인을 받은 새 `Specs@<sha>`로 구현을 재개합니다.

## 구현 근거

- [구현 구간 그래프·분기](src/productforge/build_graph.py), [구현·통합·점검·검토 Activity](src/productforge/build_activities.py), [BuildSegmentWorkflow](src/productforge/workflows.py)
- [DispatchPlan 검증·스케줄러](src/productforge/plan.py), [불변 명세 AC 파서](src/productforge/acceptance.py), [명령 증거 수집](src/productforge/evaluation.py), [변경 수준 제안](src/productforge/lanes.py), [알림 발송](src/productforge/notify.py)
- 구현 절차 skill(`productforge-build` skill), [동작 명세](SPEC.md), [역할별 실행기](config/executors.json), [경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md), [[runtime]], [[status]]
