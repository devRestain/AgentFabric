# 명세 루프

> [!note] 현재 방식(revision 1) 설명
> 이 페이지의 명세 루프와 거시 검토는 지금 실행되는 **revision 1**입니다. 아직 구현하지 않은 개편(revision 2) 계획은 [[redesign|개편 계획]]에 있습니다. [SPEC.md](SPEC.md)는 개편 목표를 기준으로 하므로 이 페이지의 설명과 다를 수 있습니다.

명세 루프는 사용자의 의도와 결정(`ADR`), 방향 지시(`steering`)를 바탕으로 **사람이 검토·승인할 수 있는 수준의 명세**를 자동으로 작성·검증하는 과정입니다. 반복·재시도·라운드 예산은 Host Temporal 위에서 도는 등록된 워크플로가 소유하며, 각 제공자 노드는 새 interactive `hc` 창에서 실행됩니다([SPEC.md](SPEC.md), [graph.py](src/productforge/graph.py), [workflows.py](src/productforge/workflows.py)).

## `spec_round` 그래프와 전체 흐름

{{svg:spec-round}}

위 그림을 순서대로 따라가면 다음과 같습니다. 한 번의 `SpecRoundWorkflow`는 `draft`(Neon 초안 작성) → `commit_draft`(자동 커밋) → `find_issues`(Codex 문제 찾기) → `revise`(Neon 수정) → `commit_revise`(자동 커밋) → `review`(Sonnet 라운드 검토) 순으로 흐릅니다. 검토가 `pass`이면 `ready`로 끝나고, `fail`이지만 라운드 예산(기본 2)이 남아 있으면 라운드 번호를 1 올린 뒤 `draft`를 건너뛰고 `find_issues`부터 다시 돕니다. 예산을 다 쓰면 `budget_exhausted`로 끝나며, 어느 노드에서든 사람 판단이 필요(`needs_human: true`)하면 즉시 `needs_human`으로 종료합니다. 마지막 단계까지 준비되면 `SpecMacroReviewWorkflow`가 Opus 거시 검토와 제출 조건 검사(readiness gate)를 거쳐 PR 제출 가능 여부(`ready_for_pr`)를 판정합니다.

## `spec_round`의 노드와 분기

`spec_round`는 [graph.py](src/productforge/graph.py)에 정의된 LangGraph `StateGraph`이며, `SpecRoundWorkflow`([workflows.py](src/productforge/workflows.py))가 `temporalio-langgraph`와 메모리 체크포인터(`InMemorySaver`)로 실행합니다. 모델이 일하는 4개 노드는 Temporal Activity(`execute_in: "activity"`, 제한 시간 15분, heartbeat 35초, 최대 3회 시도)로 돌고, 커밋 호출과 상태 전이·분기 판단은 Workflow 안에서 결정적으로 실행됩니다.

| 노드 | 실행 주체 | 역할과 쓰기 범위 | 분기 조건 |
|---|---|---|---|
| `draft` → `commit_draft` | `spec_draft_full`(레벨 0·1 전체 초안, Neon xhigh) 또는 `spec_draft_detail`(그 밖, Neon medium) → `commit_spec` | 브리프와 방향 지시를 읽고 `<project>/spec/*.md`를 작성한 뒤 JSON 결과를 기록합니다. 이어서 `commit_spec` Activity가 변경을 커밋합니다. | `needs_human: true` → `finalize`, 그 외 → `find_issues` |
| `find_issues` | `spec_issue_finder` (GPT-6.2 Sol, 읽기 전용) | `<project>/spec/`의 모순·빈틈·검증 불가 기준을 찾아 심각도(`high`/`medium`/`low`)와 함께 JSON으로 보고합니다. | `needs_human` 이슈가 1건 이상 → `finalize`, 그 외 → `revise` |
| `revise` → `commit_revise` | 그 라운드의 초안 역할 → `commit_spec` | 지적된 이슈를 반영해 `<project>/spec/*.md`를 고치고, `commit_spec` Activity가 변경을 커밋합니다. | `needs_human: true` → `finalize`, 그 외 → `review` |
| `review` | `spec_issue_review` (Claude Sonnet 5.5, 읽기 전용) | 수정 결과가 높은 심각도 이슈와 해당 레벨 규칙, 모든 방향 지시를 충족했는지 독립 검토합니다. | `needs_human` → `finalize`, `pass` → `finalize`(`ready`), `fail` & `round < budget` → `next_round` → `find_issues`, `fail` & 예산 소진 → `finalize`(`budget_exhausted`) |

### 종료 처리와 실패·차단 경로

- **레벨 기록 커밋**: `SpecRoundWorkflow`가 끝나면 워크플로 자신이 `<project>/levels/L<level>.md`에 `level`, `result`, 현재 `spec_digest`, `workflow_id`, Temporal 시각 기준 UTC `date`를 써서 커밋합니다([workflows.py](src/productforge/workflows.py), [activities.py](src/productforge/activities.py)).
- **`ready`**: 작업 브랜치를 통합한 뒤 `productforge-mode`를 다시 돌려 레벨 0·1이면 `STEER`로, 레벨 2이면 거시 검토로 넘깁니다.
- **`budget_exhausted`**: 작업트리와 이슈 목록, 사용 라운드를 보존하고 사용자에게 범위 조정·예산 추가·중단 중 선택을 묻습니다. 자동으로 새 워크플로를 열어 예산을 우회하지 않습니다(`productforge-spec` skill).
- **`needs_human`**: 그래프 노드는 질문 파일을 직접 쓰지 않고 JSON `questions` 배열로 반환합니다. `blacksmith`가 이를 통합 체크아웃의 `<project>/questions/Q-<n>.md`로 직렬화·커밋한 뒤 모드를 다시 파생해 `INTERVIEW`로 넘깁니다.

## 단계별 규칙과 방향 지시 검증

### 레벨별 검사 기준 (`level` 0, 1, 2)

[activities.py](src/productforge/activities.py)의 `_level_rules()`와 `_spec_format_rules()`는 입력 `level`에 따라 작성·탐색·검토 노드에 서로 다른 기준을 부여합니다.

- **레벨 0 (골격)**: 목표, 범위, 용어집, 주요 흐름, 요구사항 제목과 한 줄 의도, 미결 사항만 다룹니다. 일관성만 검사하며 `AC`/`Verify` 누락으로 검토를 실패시키지 않습니다.
- **레벨 1 (동작)**: 요구사항별 기대 동작을 구체화하고 빠진 흐름과 모순을 찾습니다. 여전히 `AC`/`Verify` 누락은 실패 사유가 아닙니다.
- **레벨 2 (수용 기준)**: 제출 조건 검사가 읽는 정확한 마크다운 형식(`## REQ-<n>: <title>`, `- AC-<n>-<m>: <criterion>`, 들여쓴 `  - Verify: <명령 또는 관찰 가능한 동작>`)과 검증 가능성, 경계 사례를 검사합니다.

### 방향 지시(`steering`) 강제 검증

`_steering_context()`는 작업트리의 모든 `<project>/steering/S-*.md` 파일을 읽어 사용자 원문과 지시 ID(`S-<n>/D<k>`)를 `draft`·`find_issues`·`revise`·`review`(및 경로 1의 `apply_change`·`change_review`) 프롬프트에 넣습니다([activities.py](src/productforge/activities.py)).

검토 노드(`review`, `change_review`)는 모든 지시 ID에 대해 `steering_applied` 근거 배열을 반환해야 합니다. `_steering_findings()`가 결과를 검사해 지시 ID가 하나라도 빠졌거나 중복되었거나 `applied: false`이면 높은 심각도 지적을 추가하고 판정을 코드에서 강제로 `fail`로 바꿉니다.

## 거시 검토와 제출 조건 검사(Readiness Gate)

명세가 통합되면 `SpecMacroReviewWorkflow`([workflows.py](src/productforge/workflows.py))가 두 단계를 차례로 실행합니다.

1. **스냅숏 해시 계산(`compute_spec_snapshot`)**: `<project>/spec/` 아래 모든 일반 파일을 상대 경로 순으로 정렬해 경로 길이·경로·내용 길이·원본 바이트를 SHA-256으로 해시(`spec_digest`, `sha256:...`)하고 현재 Git HEAD 커밋을 기록합니다([gate.py](src/productforge/gate.py)).
2. **Opus 거시 검토(`macro_review`)**: `spec_macro_review`(Opus 5.5, 읽기 전용)가 통합된 명세의 파일 간 일관성, 요구사항 완전성, 모순 부재, `AC`/`Verify` 검증 가능성을 검토합니다. 결과 JSON의 `digest` 필드는 입력받은 `spec_digest`와 글자 하나 틀리지 않게 일치해야 합니다.
3. **제출 조건 검사(`run_readiness_gate`)**: [gate.py](src/productforge/gate.py)의 `check()`가 아래 4가지 조건을 모두 fail-closed로 검사합니다. 파일 형식 오류, 닫히지 않은 코드 블록, 잘못된 `REQ`/`AC`/`Verify` 문법, 심볼릭 링크도 모두 실패로 처리합니다.
   - 열려 있는 차단 질문(`blocking: true`, `status: open`)이 0건일 것
   - 모든 `REQ-<n>`에 하나 이상의 `AC-<n>-<m>`이 있고, 모든 `AC`에 비어 있지 않은 `Verify:`가 있을 것
   - 열려 있는 높은 심각도 이슈(`open_high_issues`)가 0건일 것
   - 거시 검토 판정이 `pass`이고, 검토한 `digest`가 현재 `spec/` 스냅숏의 `digest`와 정확히 일치할 것

최종 `ready_for_pr`은 게이트 통과, `verdict == "pass"`, `digest` 일치가 모두 성립할 때만 `true`가 됩니다. 검토가 끝난 뒤 명세나 메타데이터를 수정해 커밋이 바뀌면 이전 검토는 무효가 되어 다시 검토해야 합니다.

## 변경 경로 1과 2의 명세 처리

이미 승인된 명세를 고칠 때는 전체 3단계 루프를 매번 돌리지 않고 확정된 변경 경로에 맞춰 축소된 흐름을 씁니다([[flow]]).

### 경로 1: `SpecChangeWorkflow` (작성 1회 + 검토 1회)

소수의 수용 기준만 바꾸는 Lane 1은 `SpecChangeWorkflow`([workflows.py](src/productforge/workflows.py), [activities.py](src/productforge/activities.py))가 처리합니다. 예산은 `budget=1`로 고정되며 다른 값은 비재시도 오류로 거부합니다.

1. **`apply_change` (`spec_draft_detail`, Neon medium)**: 사용자가 확정한 `<project>/changes/CR-<n>.md`의 변경분만 관련 요구사항 섹션에 반영하고, CR 파일의 `## Delta`를 채우며 `status: applied`로 바꿉니다. 코드가 전후를 비교해 원래의 `Request`·`Lane`·다른 front matter를 건드렸거나 관련 없는 파일을 신고하면 오류로 막습니다.
2. **커밋과 스냅숏**: `commit_spec`으로 커밋한 뒤 `compute_spec_snapshot`으로 정확한 `spec_digest`를 계산합니다.
3. **`change_review` (`spec_issue_review`, Sonnet)**: 적용된 변경분과 인접 섹션, `AC`/`Verify`, 방향 지시 반영 여부를 정확한 `digest` 기준으로 1회 독립 검토합니다. 검토 도중 `spec_digest`가 바뀌면 실패 처리합니다.
4. **`run_readiness_gate`**: 별도의 이슈 탐색 루프나 Opus 거시 검토 없이, `change_review`의 `pass` 판정과 `digest`를 거시 검토 기록 자리에 넣어 제출 조건 검사를 통과하면 `ready_for_pr`로 종료합니다.

### 경로 2: 범위 제한 라운드와 집중 거시 검토(`focus`)

새 요구사항을 추가하는 Lane 2는 확인된 CR의 관련 요구사항 ID로 `SpecRoundInput.requirements`를 제한해 레벨 1~2 `spec_round`를 실행합니다(`productforge-spec` skill). 이어서 `SpecMacroReviewWorkflow`를 시작할 때 `focus` 필드에 변경된 요구사항 ID 목록(예: `["REQ-3"]`)을 전달합니다.

`run_macro_review()`([activities.py](src/productforge/activities.py))는 이 `focus` 목록을 Opus 프롬프트에 넣어 **변경된 섹션과 인접 섹션의 일관성**에 집중해 검토하게 하되, 마지막 `run_readiness_gate`는 전체 프로젝트 명세의 제출 조건을 그대로 검사합니다.

## 한국어 진행 알림

모든 노드 시작·종료와 워크플로 종료는 결정적 식별자 `notice_id` (`<workflow_id>:<node>:<round>:<phase>`)를 붙여 독립 `notify` Activity로 전달됩니다([graph.py](src/productforge/graph.py), [notify.py](src/productforge/notify.py)). Discord 전송은 Host 전송 기능을 통해 `notice_id`를 중복 방지 키로 보내므로, 재시도해도 같은 메시지가 두 번 올라가지 않습니다.

- **정적 템플릿 기반 렌더링**: 표시 문구는 모두 [알림 문구](config/notice-templates.ko.json)가 소유하며, 코드는 프로젝트·라운드·단계·건수 같은 사실값만 넘깁니다([notice_templates.py](src/productforge/notice_templates.py)). 템플릿은 `<node>.<phase>.<status>` → `<node>.<phase>` → `default` 순서로 찾습니다.
- **진행 막대와 경과 시간**: 워크플로가 계산한 단계 수(1라운드 4단계, 2라운드 이상 3단계, 거시 검토+게이트 2단계, 경로 1 변경+검토 2단계)로 진행 막대(`▰`/`▱`)를 채우고, Temporal 시각 기준 경과 시간을 `1분 미만`, `N분`, `N시간 M분`으로 표시합니다. 레벨이 있는 명세 라운드는 `골격 단계`·`동작 단계`·`수용 기준 단계` 표지도 함께 붙입니다.
- **노드가 직접 쓰는 한국어 요약**: 별도 번역 모델을 두지 않고 기존 제공자 노드가 결과 JSON의 `summary`를 한국어 1~2문장(200자 이하, 해시·경로·ID 제외)으로 작성합니다. 종료 알림의 마지막 줄(`└ ${summary}`)에 이 요약이 들어가며, 원문 `detail`은 outbox에만 남깁니다.
- **시작 알림 음소거**: 기본 설정(`muted`)에서 모든 노드 시작 알림(`*.start`)은 outbox에 `muted`로 기록만 하고 Discord로 발송하지 않습니다.

## 구현과 실제 관찰 구분

- **실제 관찰됨**: Host Temporal 위에서 실제 모델 창(Neon·Codex·Sonnet)으로 `SpecRoundWorkflow` 1라운드 `ready` 완료, `revise` 중 Worker 강제 종료 후 실행 중인 창에 재접속해 중복 창·중복 알림 없이 완료, Opus `SpecMacroReviewWorkflow`와 `readiness_gate` 통과, 진행 막대·경과 시간·한국어 요약이 포함된 Discord 알림 발송([명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md)).
- **구현 완료(실제 운영 실행 기록 대기)**: `budget_exhausted`·`needs_human` 종료의 실제 실행(워크플로 테스트로 검증), 레벨 0~2 단계 진행과 `levels/L<n>.md` 커밋, `steering_applied` 강제 검증, Lane 1 `SpecChangeWorkflow`, Lane 2 `focus` 거시 검토, `blacksmith`가 실제 명세 PR을 여는 흐름([[status]]).

## 구현 근거

- 그래프와 워크플로: [graph.py](src/productforge/graph.py), [workflows.py](src/productforge/workflows.py), [models.py](src/productforge/models.py)
- 노드 Activity와 스키마: [activities.py](src/productforge/activities.py), [schemas.py](src/productforge/schemas.py), [git_ops.py](src/productforge/git_ops.py)
- 제출 조건 검사: [gate.py](src/productforge/gate.py)
- 한국어 알림: [notice_templates.py](src/productforge/notice_templates.py), [notify.py](src/productforge/notify.py), [알림 문구](config/notice-templates.ko.json)
- 절차와 관찰 기록: `productforge-spec` skill, [명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md)
