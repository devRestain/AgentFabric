# 명세 문서 구조

ProductForge는 새 프로젝트의 명세를 **네 가지 읽기 층(`layered`)**으로 나누어 저장합니다. 사람은 맨 위층의 쉬운 글만 읽고 방향이 맞는지 판단할 수 있고, 기계와 구현 도구는 아래층으로 내려가 정확한 계약과 세부 값을 읽습니다([SPEC.md](SPEC.md), [pf-spec-author 지침](worker-skills/pf-spec-author/SKILL.md)).

> [!status] 구현과 관찰 범위
> - **소스에 구현됨**: 계층형 경로 판별·구조 검사·결정적 이전([specs.py](src/productforge/specs.py)), 개요 보존 검사와 계층 지침([spec_v2_activities.py](src/productforge/spec_v2_activities.py), [spec_v2_workflows.py](src/productforge/spec_v2_workflows.py)), 기능 폴더 작업 공간([spec_feature_nodes.py](src/productforge/spec_feature_nodes.py)), 구현 루프의 연결 세부 문서 읽기([acceptance.py](src/productforge/acceptance.py)).
> - **시험으로 확인함**: 모의 응답과 임시 Git 저장소를 쓴 단위·워크플로 시험([test_specs_layered.py](tests/test_specs_layered.py), [명세 통합 시험](tests/test_spec_v2_integration.py), [부모·자식 통합 시험](tests/test_spec_combined.py))이 있습니다. 시험 통과는 실제 운영 실행의 증거가 아닙니다.
> - **계획됨(아직 실행하지 않음)**: 기존 `knowledgeos` 프로젝트를 계층형 구조로 옮기는 작업은 소유자가 이 이전 경로를 시험하려고 계획한 실행이며, 아직 실행하거나 관찰하지 않았습니다([PROJECT_STATE.md](PROJECT_STATE.md), [[status]]).

## 왜 네 층으로 나누나

예전에는 명세 개요나 기능 파일 하나에 배경 설명, 설계 선택, 요구사항, 파일 경로, 기본값까지 한꺼번에 담았습니다. 그래서 사람이 전체 방향을 빠르게 검토하기 어려웠고, 모델에 들어가는 문서 크기와 토큰 소모도 커졌습니다.

계층형 구조는 **읽는 사람**과 **읽는 도구**를 나누어 문제를 풉니다. 소유자는 위층에서 시작해 내용을 충분히 이해한 시점에서 읽기를 멈출 수 있습니다. 기계와 검증자는 링크를 따라 아래층의 요구사항과 세부 사실까지 빠짐없이 읽습니다.

핵심 원칙은 단순합니다. **하나의 사실은 그 사실을 필요로 하는 가장 아래층에만 적습니다.** 위층은 그 내용을 쉬운 한국어로 요약해 아래층으로 연결하고, 같은 사실을 두 층에 겹쳐 적지 않습니다.

## 네 가지 읽기 층과 폴더 구조

```text
Vaults/Specs/<project>/spec/
  index.md                          L1 전체 개요 (사람용, 3분 요약)
  map.md                            L3 기계용 기능 지도와 REQ 대역
  choices.md                        L2 작성자의 설계 선택 (0–7개 또는 없음)
  ontology.md                       L2 공통 용어와 관계
  contracts/
    index.md                        L2/L3 여러 기능에 걸친 공유 계약 요약
    <name>.md                       L4 한 공유 규칙의 긴 설명 (선택)
  background/<name>.md              L2–L4 공유 배경과 출처 근거 (선택)
  features/<fid>/
    index.md                        L2 기능별 쉬운 개요
    requirements.md                 L3 기능별 REQ · AC · Verify 계약
    details/<name>.md               L4 구체적 값, 형식, 경로, 소스 근거 (선택)
```

| 층 | 파일 | 독자 | 담는 내용과 규칙 |
|---|---|---|---|
| L1 | `spec/index.md` | 사람(소유자) | 무엇을 누구를 위해 만드는지, 하지 않는 일, 주요 흐름, 기능 묶음(기능 개요 링크), 더 읽을거리 링크를 담습니다. 요구사항 번호, 커밋, 경로, 기본값 같은 기계용 정보는 적지 않습니다. |
| L2 | `features/<fid>/index.md`, `choices.md`, `ontology.md`, `contracts/index.md`, `background/<name>.md` | 사람 | 한 문서에 한 주제만 쉬운 한국어로 씁니다. 기능 개요는 역할·입출력·예외·관련 기능을 풀고, `choices.md`는 비차단 설계 선택을 0–7개 적으며, `ontology.md`는 용어·관계를, `contracts/index.md`는 공유 규칙을 한 문장씩 정리합니다. |
| L3 | `spec/map.md`, `features/<fid>/requirements.md` | 기계와 검토자 | `map.md`는 `## 기능 지도` 표에 기능 ID, `features/<fid>/index.md` 링크, 겹치지 않는 `REQ` 구간, 한 줄 설명을 둡니다. `requirements.md`는 `## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>`, `  - Verify: <확인 방법>`을 담습니다. |
| L4 | `features/<fid>/details/<name>.md`, `contracts/<name>.md`, 깊은 `background/<name>.md` | 구현자·세부 검토자 | 구체적인 수치, 형식, 파일 경로, 커밋 ID, 코드 근거, 긴 조건 표를 주제별 파일로 둡니다. `details/` 파일 안에는 `## REQ-` 제목을 두지 않습니다. |

### 작성 목표와 기계적 검사의 차이

L1의 약 2,000–4,000자, 기능 개요의 약 800–2,000자, 설계 선택 0–7개, "한 문장에 한 생각" 같은 문장 기준은 **편집 목표**입니다. 분량이 넘치면 문장을 억지로 줄여 압축하지 말고, 세부 사실을 아래층으로 내려 보냅니다.

코드(`outline_check`)가 기계적으로 확인하는 항목은 정해져 있습니다([specs.py](src/productforge/specs.py)).

- 계층형에서 허용된 경로만 썼는지(`details/`와 `background/`는 하위 폴더를 두지 않음)
- 이전 레이아웃 파일(`contracts.md`, 평면 `features/<fid>.md`)이나 `index.md` 안의 `## 기능 지도`·`## 공유 계약`을 섞지 않았는지
- 모든 `.md` 파일이 `# <제목>`으로 시작하고, `index.md`에서 링크를 따라 닿을 수 있는지
- 필수 링크(`index.md` → `map.md`·`choices.md`·`ontology.md`·`contracts/index.md`, `map.md` → 각 `features/<fid>/index.md`, `features/<fid>/index.md` → `requirements.md`)가 빠지지 않았는지
- `map.md`와 `features/<fid>/` 폴더가 일대일로 맞고, `## REQ-`가 `requirements.md` 안에만 있으며 할당된 번호 구간에 속하는지

편집 목표나 문장 가독성, 계층 분리 상태는 자동 통과 조건이 아닙니다. 검토자도 가독성과 계층 분리에 관한 의견은 비차단 참고 메모로만 남기며, 그것만으로 검토를 실패시키지 않습니다.

## 누가 어떤 파일을 쓰나

개요 단계와 주기 단계의 파일 쓰기 권한은 코드와 지침으로 나뉩니다([[spec-loop]]).

| 역할 | 고칠 수 있는 파일 | 하지 않는 일 |
|---|---|---|
| 개요 작성자(`Outline`) | `index.md`, `map.md`, `choices.md`, `ontology.md`, `contracts/**`, `background/**`, 기능 뼈대(`features/<fid>/index.md` · `requirements.md`) | `requirements.md` 본문을 밖으로 옮기지 않으며, `details/` 폴더나 파일을 직접 만들지 않습니다. 범위 지정(`scope`) 실행에서는 계획된 기존 파일의 지정 범위만 고칩니다. |
| 기능 작성·수정자(`Detail`, `find_fix` / `fix`) | 배정된 한 기능 폴더(`spec/features/<fid>/`) 안의 `index.md`, `requirements.md`, `details/<name>.md` | 다른 기능이나 공유 문서를 열거나 고치지 않습니다. 공유 규칙 변경이 필요하면 `outline_proposals`로 제안합니다. |
| 검토자(`review`, `integrated_review`) | 없음(읽기 전용) | 명세 본문을 수정하지 않습니다. |

기능 상세 작성(`Detail`)이나 수정(`find_fix` · `fix`)에서 새로 쓰거나 고쳐 쓰는 구체적 사실은 `details/<name>.md`에 넣습니다. 기능 동작이 바뀌면 같은 폴더의 `index.md`도 쉬운 말로 맞춥니다. `details/` 파일은 반드시 그 기능의 `requirements.md`나 다른 `details/` 문서에서 링크로 연결되어야 합니다.

## 구현 루프(BUILD)가 명세를 읽는 방식

구현 루프(`BuildSegmentWorkflow`)의 `prepare` 단계는 사람이 승인해 병합한 불변 명세 커밋(`Specs@<sha>`)에서 작업 계획(`DispatchPlan`)이 인용한 요구사항과 인수 기준을 직접 읽습니다([acceptance.py](src/productforge/acceptance.py), [build_activities.py](src/productforge/build_activities.py)).

1. 계층형 명세라면 `map.md`에 등록된 기능의 `features/<fid>/requirements.md`에서만 인용된 `## REQ-<n>` 절을 찾습니다.
2. 그 `REQ` 절 안에 같은 기능의 `details/<name>.md`로 가는 링크가 있으면 해당 문서도 함께 읽습니다.
3. 읽어 들인 `details/` 문서가 같은 기능의 다른 `details/` 문서를 연결하면 연쇄로 따라가 모두 모읍니다.
4. 각 `REQ` 절 뒤에 연결된 `details/` 본문을 붙여 구현·검토·인수 기준 평가 프롬프트에 그대로 전달합니다([[build-loop]]).

인용한 요구사항이 빠졌거나, 연결된 `details/` 파일이 없거나 읽을 수 없으면 `prepare` 단계가 즉시 실패로 멈춥니다.

## 기존 프로젝트 유지와 계층형 이전

이미 `legacy` 또는 `split` 구조로 만든 프로젝트는 **기본적으로 기존 구조를 그대로 유지**합니다.

- **`legacy`:** `index.md` 안에 `## 공유 계약`과 `## 기능 지도`가 있고, 기능은 평면 `features/<fid>.md` 파일입니다.
- **`split`:** `contracts.md`만 따로 두고, `index.md`에 `## 기능 지도`가 있으며, 기능은 평면 `features/<fid>.md` 파일입니다.

예전에 쓰던 `spec/contracts.md`로만 옮기는 이전 경로는 폐기했습니다. 명시적인 계층형 이전 지정 없이 레이아웃 이전을 요구하는 지시가 들어오면 `needs_human`으로 멈춥니다.

소유자가 계층형 이전을 분명히 요청하고 승인하면 다음 순서로 진행합니다.

1. **소유자 지시와 전체 모드 승인:** 소유자가 계층형 이전을 명시한 `outline_revise`를 확정하면, `blacksmith`가 전체 흐름(`scope` 생략, `layout_migration: "layered"`)의 `SpecOutlineWorkflow` 실행을 안내하고 소유자 동의를 받아 시작합니다([[flow]]).
2. **결정적 파일 이동 (`migrate_to_layered`):** 작성자 창을 띄우기 전에 코드(`v2_migrate_layout` Activity)가 파일을 먼저 옮겨 `spec(<project>): migrate layout to layered` 커밋을 만듭니다. `features/<fid>.md`를 `features/<fid>/requirements.md`로 옮기고, `map.md`·`choices.md`·`contracts/index.md`·임시 `features/<fid>/index.md`를 생성하며, 상대 링크를 새 위치에 맞게 고칩니다. 이때 `REQ`/`AC`/`Verify` 본문과 `toml spec-graph` 블록의 바이트는 그대로 보존하며, 이전 전후의 `outline_check`를 모두 통과할 때만 디스크에 씁니다([specs.py](src/productforge/specs.py)).
3. **개요 작성자의 L1/L2 재작성:** 파일 이동이 끝나면 개요 작성자(`Outline`)가 옛 `index.md`를 L1 개요로 다시 쓰고, 기계적 세부 내용은 `background/<name>.md`로 내려 보냅니다. 임시 상태였던 `features/<fid>/index.md`를 L2 개요로 채우고, 필요하면 `spec-graph` 블록이 없는 긴 계약 설명만 `contracts/<name>.md`로 옮깁니다. 기존 `requirements.md` 내용과 `contracts/index.md`의 `RULE` 제목·`toml spec-graph` 블록이 바뀌지 않았는지 코드가 다시 확인합니다([spec_v2_activities.py](src/productforge/spec_v2_activities.py)).
4. **승인 뒤 전체 검증 주기:** 레이아웃이 바뀌면 모든 기능의 검증 기준(`basis`)도 함께 달라집니다. 따라서 소유자가 `outline_approve`로 개요를 승인한 뒤에는 전체 검증 주기(`SpecCycleWorkflow` 전체 모드)를 실행해 모든 기능을 다시 검증합니다. 이 주기에서도 상세 작성은 이월 지적, 답변된 질문, 누락된 `AC`/`Verify`, 대기 중인 `adjust` 등 통상 대상에만 실행합니다.
5. **기존 요구사항 본문의 `details/` 분리 (나중 단계, 선택):** 이전 직후에 기존 `requirements.md` 안의 구체적 사실을 자동으로 `details/`로 쪼개지는 않습니다. 기존 요구사항 본문을 `details/`로 분리하려면, 이전이 끝난 뒤 소유자가 계층 분리를 요청하는 별도의 `adjust` 지시를 확정해야 합니다. 이 작업은 명시적으로 승인된 비범위 지정 주기(`scope` 생략, 대상 `features` 목록 지정)로만 실행하며, `micro`나 `focused`로는 실행하지 않습니다.

> [!note] `knowledgeos` 이전의 현재 상태
> 기존 `knowledgeos` 프로젝트를 계층형 구조로 옮기는 작업은 위 이전 경로를 확인하기 위해 소유자가 **계획해 둔 시험 실행**입니다. 아직 실제로 실행하지 않았으며, 완료된 관찰 기록이 아닙니다([PROJECT_STATE.md](PROJECT_STATE.md)).

## 구현 근거

- 계층 구조 정의, 검사, 결정적 이전: [specs.py](src/productforge/specs.py)
- 개요·이전 Activity와 보존 검증: [spec_v2_activities.py](src/productforge/spec_v2_activities.py), [spec_v2_workflows.py](src/productforge/spec_v2_workflows.py)
- 기능 폴더 작업 공간과 구조 추가 검사: [spec_feature_nodes.py](src/productforge/spec_feature_nodes.py)
- BUILD의 요구사항·연결 세부 문서 읽기: [acceptance.py](src/productforge/acceptance.py), [gate.py](src/productforge/gate.py)
- 작성 기준과 모의 시험: [pf-spec-author 지침](worker-skills/pf-spec-author/SKILL.md), [test_specs_layered.py](tests/test_specs_layered.py), [SPEC.md](SPEC.md), [README.md](README.md)
- 관련 페이지: [[spec-loop]], [[flow]], [[build-loop]], [[runtime]], [[status]]
