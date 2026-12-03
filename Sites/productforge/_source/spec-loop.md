# 명세 루프

명세 루프는 사용자의 의도를 **사람이 검토·승인할 수 있는 명세**로 만드는 과정입니다. 개요(Outline) 한 번과 주기(Cycle) 여러 번으로 나뉘고, 반복·재시도·예산은 Temporal 워크플로가 소유합니다. 모델은 새 `hc` 창에서 정해진 파일만 씁니다([SPEC.md](SPEC.md), [spec_v2_workflows.py](src/productforge/spec_v2_workflows.py), [spec_v2_activities.py](src/productforge/spec_v2_activities.py)).

> [!status] 구현·시험·실행
> 이 페이지의 워크플로는 소스에 구현되어 있고 단위·워크플로 시험이 있습니다. 실제 모델 창으로는 **아직 실행하지 않았습니다**([[status]]).

## 명세 파일과 기록

```text
Vaults/Specs/<project>/
  brief.md               선택. 처음 대화의 정리            (blacksmith)
  spec/
    index.md             목표, 범위, 주요 흐름, 기능 지도, 공통 약속   (개요)
    ontology.md          용어와 관계                        (개요)
    features/<fid>.md    기능 하나에 파일 하나              (개요 뼈대 → 주기에서 상세)
  directions/D-<n>.md    사용자 지시 원문과 정리            (blacksmith)
  cycles/C-<n>.md        주기 기록                          (주기 워크플로)
  questions/Q-<n>.md     질문                              (워크플로·blacksmith)
  decisions/ADR-<n>.md   결정 기록                          (blacksmith)
  STATUS.md              자동 생성 요약                     (코드)
```

`index.md`가 맨 위 문서이고 `ontology.md`와 모든 기능 파일로 링크합니다. 큰 명세를 한 파일에 몰지 않고 기능별로 나눠, 여러 기능을 따로 검토할 수 있게 했습니다.

- **기능 지도**: `index.md`의 `## 기능 지도` 표는 `기능`, `파일`, `REQ 대역`, `설명` 열을 가집니다. 기능마다 겹치지 않는 요구사항 번호 구간(예: `REQ-100`~`REQ-199`)을 줍니다.
- **공통 부분은 개요만 고칩니다**: 기능 목록, 번호 구간, `## 공유 계약`, `ontology.md`. 주기 중에 바꿔야 하면 제안으로 돌려주고 사용자가 결정합니다.
- **쉬운 한국어**: 명세·brief·용어·`STATUS.md`는 기술 용어와 고유명사를 빼고 쉬운 한국어로 씁니다. 검토자는 읽기 어려운 글을 낮은 심각도로 지적합니다.
- **정해진 표기**: 요구사항 `## REQ-<n>: <제목>`, 수용 기준 `- AC-<n>-<m>: <기준>`, 그 아래 들여쓴 `  - Verify: <확인 방법>`.

기록의 형식을 읽고 쓰는 코드는 [specs.py](src/productforge/specs.py)입니다. 형식이 틀린 기록은 건너뛰지 않고 오류가 됩니다. `python -m productforge.specs check`로 한 프로젝트 전체를 검사합니다.

## 개요 워크플로 (`SpecOutlineWorkflow`)

시작 조건은 새 개요 작성, 또는 확정된 개요 수정 지시입니다.

```text
outline (Neon xhigh)  →  커밋  →  형식 검사 (코드)
                                      |
                    실패 → 실패 목록을 주고 한 번만 다시 쓰기 → 커밋 → 다시 검사
                                      |
          질문 파일 · 지시 상태 · STATUS.md  →  기록 커밋  →  종료 알림
```

작성자가 `spec/` 아래만 쓰면 코드가 커밋하고 형식을 검사합니다. 검사에 실패하면 실패 목록을 주고 **한 번만** 다시 쓰게 합니다. 답 없이는 진행할 수 없는 차단 질문이 나오면 검사를 건너뛰고 질문을 남깁니다. 내용 검토는 사용자가 직접 합니다.

코드가 검사하는 것은 다음과 같습니다: `index.md`와 `ontology.md`의 필수 절(`## 기능 지도`, `## 공유 계약`, `## 용어`, `## 관계`), 기능 표와 실제 파일의 일치, 기능 파일마다 요구사항이 하나 이상 있고 자기 번호 구간 안에 있는지, 번호 중복, `spec/` 안의 상대 링크가 깨지지 않았는지, 모든 파일이 `index.md`에서 링크로 닿는지.

| 결과 | 뜻 |
|---|---|
| `outlined` | 검사 통과. 반영한 수정 지시를 `applied`로 표시하고 지시마다 반영 여부를 보고 |
| `check_failed` | 다시 쓴 뒤에도 실패. 실패 목록을 보고 |
| `needs_human` | 질문이 필요. 질문 파일을 만들고 `INTERVIEW`로 |

끝나면 `blacksmith`가 깨어나 `<project>` 브랜치를 올리고 초안 PR을 열거나 갱신합니다. 워크플로는 push하거나 PR을 열지 않습니다(`spec-git` skill).

## 주기 워크플로 (`SpecCycleWorkflow`)

개요가 승인된 뒤 시작합니다. 주기 하나는 여섯 단계입니다.

```text
1. detail             상세 작성 (Neon xhigh, 한 명)
2. 기능 루프          대상 기능마다 SpecFeatureWorkflow (기본 동시 상한 2개)
3. merge              통과한 기능만 병합
4. integrated_review  Opus가 합친 명세 전체를 검토
5. readiness_gate     제출 조건 검사
6. 주기 기록          결정(계속·수렴·중단) → C-<n>.md, STATUS.md
```

### 1. 상세 작성

첫 주기에는 모든 기능의 동작·수용 기준·확인 방법을 씁니다. 이후 주기에는 **마지막으로 검증을 진행한 주기**에서 넘어온 지적(통과하지 못한 기능의 지적, 통합 검토의 세부 수준 지적)과 대기 중인 조정을 반영합니다. 중간에 상세 작성에서 멈춘 주기가 있어도 이 지적은 이어집니다. 대상 기능이 지정되면 작성자는 그 기능을 맡고, 기본값으로 최대 8개씩 차례로 씁니다. 실제 변경이 `spec/features/*.md` 밖에 있으면 커밋 단계에서 오류가 납니다.

공통 부분을 바꿔야 한다는 제안이나 차단 질문이 나오면 그때까지 작성한 내용을 커밋하고 남은 묶음, 기능 루프, 병합, 통합 검토를 건너뜁니다. 대기 중인 조정은 그대로 두고, 바뀐 기능은 다시 검증할 때까지 이전 통과를 제출 조건과 통과 수에 반영하지 않습니다.

### 2. 어떤 기능을 다시 보나

다음 중 하나에 해당하는 기능을 검증합니다.

- 이번 상세 작성에서 바뀌었거나, 직전 주기 기록이 가리키는 명세에서 이번 상세 작성 뒤의 명세까지 비교했을 때 파일이 바뀐 기능. 이 비교로 주기 기록을 남기기 전에 중단된 작업의 변경도 찾습니다.
- 지난 검증에서 넘어온 지적이 가리키는 기능.
- 아직 통과하지 못한 기능. 세부 변경 요청에서 대상 기능을 지정하면 이 항목만 그 범위로 좁힙니다.

고른 기능마다 상세 작성 직후의 커밋에서 별도의 브랜치 `wt/<project>/<fid>-c<n>`와 작업 폴더를 만들고, 자식 워크플로를 시작합니다.

## 기능 루프 (`SpecFeatureWorkflow`, `spec_feature` 그래프)

```text
find_issues   GPT-6.2 Sol high가 문제 찾기 (한 번만)
    |
revise        Neon medium이 반영 → 커밋 + 범위 검사
    |
review        Sonnet 5.5 high 검토 (최대 5회)
    |
    ├── 통과                    → ready (주기 결과 pass)
    ├── 실패, 검토 5회 미만      → fix (Neon medium) → 커밋 + 범위 검사 → review
    ├── 다섯 번째 검토도 실패    → budget_exhausted
    └── 사람 판단 필요           → needs_human
```

GPT의 문제 찾기는 처음 한 번뿐입니다. 검토에 실패하면 Neon medium이 **Sonnet의 지적만** 고쳐 다시 검토받습니다. 차단 질문이 나오면 해당 기능 루프는 끝나고 질문을 부모 주기로 돌려줍니다. 개요·상세 작성과 기능 수정·검토가 `needs_human`을 반환할 때에는 결과에 `blocking: true`인 질문이 하나 이상 있어야 합니다. 사용자가 답하고 수락된 결정 기록(`ADR`)이 생기면, 다음 개요·상세 작성과 기능 루프의 지시문에 그 답을 넣어 이어서 작업합니다.

글을 고치는 단계가 자기 기능 파일 밖을 건드리면 `scope_violation`으로 끝내고 커밋하지 않습니다. 그래프는 [spec_feature_graph.py](src/productforge/spec_feature_graph.py)에 있고, 메모리 체크포인터만 써서 영속성은 Temporal이 맡습니다.

## 병합, 통합 검토, 제출 조건

**병합**은 통과한 기능만 합칩니다. 상세 작성의 초안은 이미 프로젝트 브랜치에 커밋되어 있으며, 여기서 합치는 것은 기능 루프에서 고친 내용입니다. 병합이 충돌하면 되돌리고 그 기능을 `conflict`로 기록합니다. 합치지 않은 기능의 브랜치와 작업 폴더는 지우지 않습니다.

**통합 검토**는 합친 `spec/` 전체를 그 내용에서 계산한 지문(`digest`)과 함께 Opus에게 줍니다. 검토자는 사용자의 의도(brief, 개요, 지시) 충족과 기능 사이의 충돌을 보고, 지적마다 세부 수준(`detail`)인지 큰 그림 수준(`outline`)인지 표시합니다. 결과의 지문은 준 값과 같아야 합니다.

**제출 조건 검사**([gate.py](src/productforge/gate.py))는 다섯 가지를 모두 요구합니다. 파일이 없거나 형식이 틀리면 실패입니다.

1. 열려 있는 차단 질문이 없습니다.
2. 모든 요구사항에 수용 기준과 비어 있지 않은 `Verify`가 있습니다.
3. 모든 기능이 지금 상태에서 통과했고, 심각도 높은 지적이 남아 있지 않습니다.
4. 통합 검토가 지금의 명세 지문을 통과시켰습니다.
5. 구조가 온전하고(링크, 도달 가능성, 번호 구간) 지금 개요에 승인 기록이 있습니다. 승인 뒤에 `outline_revise` 지시가 생겼다면 이미 반영한 지시여도 새 승인이 필요합니다.

## 주기 기록과 결정

주기가 기록 단계에 이르면 `cycles/C-<n>.md`를 남깁니다. 앞부분은 주기 번호, 워크플로 ID, 기준 커밋, 개요 승인, 결정과 멈춘 이유, 지문이고, 본문은 한국어 요약 표와 전체 기록(JSON)입니다. 기록에는 넘겨받은 지적과 조정, 바뀐 기능, 기능별 결과(`pass`, `budget_exhausted`, `needs_human`, `conflict`, `scope_violation`)와 검토 횟수·지적·브랜치, 병합한 기능, 통합 검토, 제출 조건 결과, 새 질문이 들어갑니다.

JSON의 `final_commit`은 기능 병합을 마쳤을 때의 명세 커밋입니다. 상세 작성에서 멈췄다면 그때까지 작성한 명세 커밋을 담습니다. 다음 주기는 이 값을 파일 비교의 기준으로 삼습니다. `final_commit`이 없는 옛 주기 기록은 Git에서 그 기록 파일을 처음 추가한 커밋을 기준으로 씁니다.

결정(계속·수렴·중단)의 규칙은 [[flow]]에 있습니다. 질문은 제출 조건 검사 전에 `questions/Q-<n>.md`로 기록합니다.

## 자동 생성 `STATUS.md`

`STATUS.md`는 손으로 쓰지 않고 [status.py](src/productforge/status.py)가 기록에서 같은 입력이면 같은 결과가 되도록 만듭니다. 현재 단계, 개요 승인, 기능 목록, 주기별 결과, 열린 질문, 대기 중인 조정, 결정 기록, 명세 PR, **재개 지점**이 들어갑니다. 개요·주기 워크플로가 끝날 때와 `blacksmith`가 기록을 쓸 때 다시 만듭니다. 워크플로는 PR 상태를 넘겨받지 않으므로 PR 줄은 `blacksmith`가 PR 정보를 주어 다시 만들 때 채워집니다. `STATUS.md`는 요약이며 판단의 근거가 아닙니다.

기능 표의 ‘최근 검증 결과’는 마지막으로 기록된 기능 검증을 보여 줍니다. 후속 주기의 상세 작성에서 기능을 고치고 검증 전에 멈추면, 표에는 이전 통과 대신 `C-<n> 재검증 대기`가 표시되고 제출 조건에서도 이전 통과를 빼고 판단합니다([status.py](src/productforge/status.py)).

검토의 지문은 `spec/`만으로 계산하므로, 기록이나 `STATUS.md`의 커밋은 검토 결과를 무효로 만들지 않습니다.

## 초안 PR과 승인

첫 개요 뒤에 초안 PR을 열고, 개요 라운드와 주기마다 갱신합니다. 수렴한 지문이 지금 내용과 같고 올린 커밋과 PR이 일치할 때만 `blacksmith`가 검토 대기로 바꿉니다. 이후 수정이 생기면 먼저 초안으로 되돌립니다. 승인과 병합은 사람만 합니다(`spec-git` skill).

## 구현 근거

- 워크플로와 그래프: [spec_v2_workflows.py](src/productforge/spec_v2_workflows.py), [spec_feature_graph.py](src/productforge/spec_feature_graph.py), [models.py](src/productforge/models.py)
- 모델 단계·커밋·병합: [spec_v2_activities.py](src/productforge/spec_v2_activities.py), [git_ops.py](src/productforge/git_ops.py), [schemas.py](src/productforge/schemas.py)
- 기록·검사·요약: [specs.py](src/productforge/specs.py), [gate.py](src/productforge/gate.py), [status.py](src/productforge/status.py)
- 절차: `productforge-spec`·`productforge-interview` skill, 계약: [SPEC.md](SPEC.md)
