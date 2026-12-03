# ProductForge 개요

> [!note] 현재 방식(revision 1) 설명
> 이 페이지는 지금 실행되는 **revision 1**을 설명합니다. 아직 구현하지 않은 개편(revision 2) 계획은 [[redesign|개편 계획]]에 있습니다. [SPEC.md](SPEC.md)는 개편 목표를 기준으로 하므로 이 페이지의 설명과 다를 수 있습니다.

ProductForge(`productforge`)는 사용자의 아이디어를 **승인된 명세**로 만들고, 그 명세를 **검증된 구현**으로 옮기는 기획·구현 에이전트 workflow Operation입니다. 대상은 AgentFabric Operation일 수도, 외부 프로그램일 수도 있습니다.

ProductForge는 워크플로 실행, 별도 명세 저장소(`Vaults/Specs`), 실행 기록과 알림 대기열(`States/Operations/productforge/`)을 소유합니다. 대상 프로그램의 소스 코드, State, 릴리스 결정은 대상 쪽에 남깁니다([SPEC.md](SPEC.md), [AGENTS.md](AGENTS.md)).

> [!status] 현재 구현과 실제 관찰 범위
> - **실제 실행 관찰됨**: 명세 작성 루프(`spec_round`)·거시 검토·제출 조건 검사·Worker 재접속 복구·한국어 진행 알림([명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md))과 System 1(Jev) 기반 변경 경로 분류([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)).
> - **시험 저장소에서 실제 실행 관찰됨**: 구현 루프 두 구간(작업 2개 `remaining_work`, 경로 0 작업 1개 `pass`), 레벨 0 라운드와 `STEER` 판정, 경로 1 변경 워크플로, 실행 중 Temporal 재시작 복구([경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)).
> - **아직 없음**: 실제 대화 창 방향 지시, SpecHub 명세 PR과 구현 PR, `blacksmith`가 실제 프로젝트를 처음부터 끝까지 진행한 기록.
> - 항목별 자세한 현황과 수락 기준은 [[status]]와 [PROJECT_STATE.md](PROJECT_STATE.md)에서 확인합니다.

## 역할과 실행기

ProductForge는 한 모델에 모든 일을 맡기지 않고 역할을 고정해 나눕니다. 각 모델은 headless 출력 모드가 아니라 `hc`가 띄운 interactive 창에서 새 세션으로 일하며, 검토자는 자신이 작성한 결과를 검토하지 않습니다([SPEC.md](SPEC.md), [역할별 실행기](config/executors.json)).

| 역할 | 실행기 | 맡은 일 |
|---|---|---|
| 관리자(Manager) | Hermes profile `blacksmith` | 명세 저장소와 PR 상태를 보고 현재 모드를 판정하고, 그래프 시작·배치 계획 작성·worktree와 창 운영·결과 보고를 맡습니다. 제품 코드, 명세 본문, 승인은 직접 쓰지 않으며 명세 내용도 논의하지 않습니다. |
| 대화 창(`dialogue`) | Claude Code, Opus 5.5 high | 막힌 질문이 있을 때 사용자와 직접 인터뷰해 결정(`ADR`)을 기록하고, 명세 단계가 끝날 때마다 초안을 한국어로 설명해 사용자의 방향 지시(`steering`)를 원문 그대로 기록합니다. |
| 기획 전체 초안(`spec_draft_full`) | Antigravity `agy`, Gemini 4 Neon xhigh | 레벨 0·1 라운드에서 프로젝트 전체 초안을 쓰고 고칩니다. |
| 기획 세부 초안(`spec_draft_detail`) | Antigravity `agy`, Gemini 4 Neon medium | 레벨 2와 요구사항 일부만 맡은 라운드의 초안·수정, 경로 1의 작은 명세 변경(delta) 반영을 맡습니다. |
| 기획 이슈 발견(`spec_issue_finder`) | `pi`, GPT-6.2 Sol high | 초안에서 모순, 빠진 흐름, 검증할 수 없는 기준을 찾습니다. |
| 기획 이슈 해결 검토(`spec_issue_review`) | Claude Code, Sonnet 5.5 high | 라운드마다 지적이 해결됐는지, 경로 1 변경이 맞게 들어갔는지 검토합니다. |
| 기획 전체 검토(`spec_macro_review`) | Claude Code, Opus 5.5 high | 통합된 명세 전체(경로 2에서는 변경 구간과 인접 구간)를 정확한 `digest` 기준으로 검토합니다. |
| 구현(`build_light`·`build_standard`·`build_complex`) | 경량: Hydrogen high / 일반: Neon medium 또는 GPT-6.2 Sol high / 고도: Neon xhigh 또는 GPT-6.2 Sol xhigh | 배치 계획이 작업마다 난이도를 정하고, 각자의 작업 worktree에서 구현합니다. 일반 역할은 통합 충돌 해결도 맡습니다. |
| 구현 검토(`build_review_light`·`build_review_complex`) | Claude Code, Sonnet 5.5 high / Opus 5.5 high | 경량: 경량·일반 작업 검토와 인수 기준 판정. 고도: 고도 작업 검토와 작업이 여럿인 구간의 통합 검토. |
| System 1 | TypeSafe System One 모델 Jev(`jev-1.14.0`, API 호출) | blacksmith가 변경 요청의 경로를 제안할 때만 쓰는 **도구**입니다. 정형 질문에 확률로 답하고, 코드가 그 답을 제안으로 바꾸며, 사용자가 확정합니다. 그래프 안에서 돌지 않고 통과(gate)를 결정하지 않습니다. |
| 승인자(Approver) | 사용자의 사람 GitHub 계정 | 명세 PR과 구현 PR을 최종 승인하고 병합합니다. 기계 계정 `IridiumScape`는 브랜치와 PR 작성만 맡고 절대 승인하지 않습니다. |

배정과 skill 고정 방법은 [[runtime]]의 "역할 배정과 skill 고정"에 있습니다.

## 아이디어에서 승인된 명세, 검증된 구현까지

ProductForge의 흐름은 **명세 작성과 사람 승인**을 거친 뒤에만 **구현**으로 넘어가도록 나뉘어 있습니다.

1. **요청 접수와 모드 판정**: `blacksmith`가 대화 기억이 아니라 `Vaults/Specs`의 파일과 GitHub PR 상태를 읽어 현재 모드(`INTERVIEW`·`STEER`·`SPEC`·`PENDING`·`APPROVED`)를 파생합니다. 이미 승인된 명세가 있는 프로젝트에 새 요청이 오면 먼저 변경 경로(Lane 0~3)를 System 1과 코드 진리표로 제안하고 사용자의 한 줄 확정을 받습니다([[flow]]).
2. **인터뷰와 명세 성숙**: 막힌 질문이 있으면 Opus Dialogue 창에서 사용자 답변을 받아 `decisions/ADR-<n>.md`로 남깁니다. 질문이 해소되면 새 명세는 골격(레벨 0) → 동작(레벨 1) → 수용 기준(레벨 2) 순서로 `spec_round`(작성 → 문제 찾기 → 수정 → 검토)를 거치고, 레벨 0·1이 끝날 때마다 Dialogue 창에서 사용자의 방향 지시를 받아 다음 라운드에 반영합니다([[spec-loop]]).
3. **거시 검토, 제출 조건 검사, 사람 승인**: 명세가 준비되면 Opus 거시 검토와 4가지 제출 조건 검사(readiness gate)를 정확한 파일 해시(`spec_digest`) 기준으로 통과한 뒤에만 `SpecHub` 저장소 `main`으로 명세 PR을 엽니다. PR이 열려 있는 동안(`PENDING`)은 아무 모델도 호출하지 않고 사람의 GitHub 승인·병합을 기다립니다.
4. **검증된 구현**: 명세 PR이 병합되어 `APPROVED`가 되어도 구현은 자동으로 시작되지 않습니다. 사용자가 정확한 승인 커밋(`Specs@<sha>`)을 지정해 구현을 요청해야 `BUILD` 모드로 들어가 `build_segment`(작업자 실행 → 통합 → 점검 → 작업별·거시 검토 → 인수 기준 평가)를 실행합니다([[build-loop]]). 구현 중 명세 결함이 드러나면 차단 질문을 남겨 다시 인터뷰와 명세 수정으로 돌아가며, 바뀐 명세는 새 사람 승인이 필요합니다.

## 사용자가 어디서 무엇을 하는가

ProductForge는 별도의 사용자용 CLI나 웹 콘솔, Discord 조작 버튼을 두지 않습니다([SPEC.md](SPEC.md)). 사용자는 세 곳에서만 상호작용합니다.

| 공간 | 사용자가 하는 일 | 특징 |
|---|---|---|
| Herdr App(모바일 포함)의 `blacksmith` 대화 | 새 프로젝트 시작, 진행 상태 확인, 변경 경로 한 줄 확정, 승인된 명세 커밋 기반 구현 요청 | `blacksmith`는 `steer` 입력 모드로 동작해 진행 중에도 방향을 조정할 수 있으며, 명세 본문 논의는 직접 하지 않고 Dialogue 창으로 연결합니다. |
| Herdr App의 Opus Dialogue 창 | 막힌 질문에 답하기(`INTERVIEW`), 레벨 0·1 초안 설명을 듣고 방향 지시하기(`STEER`) | `blacksmith`가 창 이름과 선택 방법을 안내하면 사용자가 Opus와 직접 대화합니다. 침묵이나 창 유휴 상태는 합의로 간주하지 않습니다. |
| GitHub(`SpecHub` 및 대상 저장소) | 명세 PR과 구현 PR 검토·승인·병합 | 사람 GitHub 계정만 승인할 수 있으며, `SpecHub`의 `main`에는 사람 승인 1명 필수와 변경 시 이전 승인 무효화 규칙이 적용되어 있습니다. |
| Discord (읽기 전용 알림) | 진행 막대, 라운드·단계, 경과 시간, 각 노드의 한국어 요약 수신 | 상태 전달과 PR 링크 안내만 하며 조작이나 승인 권한이 없습니다. |

## 이 위키의 구성

- [[scenario]]: 사용자가 어디서 무엇을 하면 되는지 예시로 보는 사용 시나리오
- [[flow]]: 6개 모드의 파생 우선순위, 명세 레벨 0~2와 방향 지시 기록, 변경 경로 0~3과 System 1 분류 절차
- [[spec-loop]]: `spec_round` 그래프의 노드와 분기, 단계별·방향 지시 검증, 거시 검토와 제출 조건 검사, 경로 1(`SpecChangeWorkflow`)·경로 2 처리, 한국어 알림 구조
- [[build-loop]]: 배치 계획(`DispatchPlan`) 기반 `build_segment` 구현 루프, 난이도별 구현자 실행·통합·점검·검토·인수 기준 평가
- [[runtime]]: Host Temporal, `temporalio-langgraph`, `hc` interactive 창 운영과 재접속 복구, 저장소·State·알림 경계
- [[status]]: 구현 완료 항목, 실제 관찰된 실행 기록, 미실행 항목과 상태 원장(`PROJECT_STATE.md`) 안내

## 근거 문서

이 위키는 아래 공개 근거 파일만 참조합니다. 사람용 요약은 [README.md](README.md), 동작 계약은 [SPEC.md](SPEC.md), 소유권과 작업 규칙은 [AGENTS.md](AGENTS.md), 진행·수락 기준·증거의 유일한 원장은 [PROJECT_STATE.md](PROJECT_STATE.md)입니다.

{{sources}}
