# ProductForge 개요

ProductForge(`productforge`)는 사용자의 아이디어를 승인된 명세로 만들고, 그 명세를 검증된 구현으로 옮기는 기획·구현 에이전트 workflow Operation입니다. 대상은 AgentFabric Operation이나 외부 프로그램입니다. 지금은 **계획 단계**로, 명세·결정·사전 실험 결과만 있고 실행할 수 있는 구현은 없습니다. 확인된 범위는 [[status]]에서 읽습니다.

## 계획한 흐름

Hermes profile `blacksmith`가 명세 저장소 `Vaults/Specs`와 PR 상태를 보고 단계(Mode)를 정합니다.

| Mode | 조건 | 하는 일 |
|---|---|---|
| INTERVIEW | 막혀 있는 질문이 남음 | Opus 5.5가 사용자와 대화해 결정을 기록 |
| SPEC | 질문 없음, 명세 미제출 | Neon 작성 → Codex 이슈 발견 → Neon 수정 → Sonnet 검토 루프, Opus 거시 검토, 명세 PR |
| PENDING | 명세 PR 미승인 | 실행 없이 대기 |
| BUILD | 승인된 명세 commit으로 구현 요청 | `pi-worker` 구현, 통합, 검토, 평가 |

반복·재시도·대기는 Temporal이 맡고, 각 모델은 hc가 띄운 interactive 창에서 일합니다. 승인은 사람 GitHub 계정만 할 수 있고, Discord는 진행 상황을 알리기만 합니다. 자세한 규칙은 [SPEC.md](SPEC.md), 사전 실험 결과는 [사전 실험 결과](docs/evidence/2026-11-30-feasibility.md)에 있습니다.

## 근거 문서

이 위키는 아래 파일만 공개 근거로 사용합니다. 사람이 읽는 안내는 [README.md](README.md), 동작 규칙은 [SPEC.md](SPEC.md), 소유권과 작업 지침은 [AGENTS.md](AGENTS.md), 진행과 증거는 [PROJECT_STATE.md](PROJECT_STATE.md)가 담당합니다.

{{sources}}
