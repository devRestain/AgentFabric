# ProductForge

ProductForge는 사용자의 아이디어를 **승인된 명세**로 만들고, 그 명세를 **검증된 구현**으로 옮기는 기획·구현 에이전트 workflow Operation이다. 대상은 AgentFabric Operation일 수도, 외부 프로그램일 수도 있다. 지금은 **SPEC 단계 구현까지** 되어 있다. 명세 작성 루프·거시 검토·제출 조건 검사가 Host Temporal 위에서 실제 모델 창으로 동작하는 것을 확인했고, 구현(BUILD) 루프는 아직 없다.

## 어떻게 일하는가

사용자는 Herdr App(모바일 포함)에서 에이전트와 대화하는 것으로 모든 조작을 하고, 승인만 GitHub에서 사람 계정으로 한다. Hermes profile `blacksmith`가 운영 관리자(Manager)로서 작업의 단계(Mode)를 판단하고, 고정된 작은 작업 그래프를 시작·배치한다. 그래프의 반복·재시도·대기는 Temporal이 책임진다.

| Mode | 언제 | 하는 일 |
|---|---|---|
| INTERVIEW | 막혀 있는(blocking) 질문이 남아 있을 때 | Opus 5.5 창이 사용자와 직접 대화해 결정을 기록 |
| SPEC | 질문이 없고 명세를 아직 제출하지 않았을 때 | Neon 작성 → GPT 이슈 발견 → Neon 수정 → Sonnet 검토 루프, 통합 후 Opus 거시 검토, 명세 PR |
| PENDING | 명세 PR이 승인되지 않았을 때 | 아무것도 실행하지 않고 기다림(기간 제한 없음) |
| BUILD | 승인된 명세의 정확한 commit을 지정해 구현을 요청했을 때 | 작업마다 난이도(경량·일반·고도)에 맞는 구현자에게 나눠 구현, 통합, 검토, 평가 |

각 단계 진행 상황은 ProductForge 전용 Discord bot이 알리기만 하고, 조작은 하지 않는다. 자세한 동작과 규칙은 [SPEC.md](SPEC.md)에 있다.

## 역할 배정과 skill 고정

어떤 역할을 어떤 harness·모델·effort가 맡고, 어떤 skill을 반드시 쓰고 어떤 skill은 쓰지 않는지는 [config/executors.json](config/executors.json) 한 곳에만 적는다(`<harness>:<model>:<effort>` 표기).

| 역할 | 배정 |
|---|---|
| 기획 전체 초안 (`spec_draft_full`) | antigravity:neon:xhigh |
| 기획 세부 초안 (`spec_draft_detail`) | antigravity:neon:medium |
| 기획 이슈 발견 (`spec_issue_finder`) | pi:gpt-6.2-sol:high |
| 기획 이슈 해결 검토 (`spec_issue_review`) | claude:sonnet-5.5:high |
| 기획 전체 검토 (`spec_macro_review`) | claude:opus-5.5:high |
| 구현 경량 (`build_light`) | antigravity:hydrogen:high |
| 구현 일반 (`build_standard`) | antigravity:neon:medium / pi:gpt-6.2-sol:high |
| 구현 고도 (`build_complex`) | antigravity:neon:xhigh / pi:gpt-6.2-sol:xhigh |
| 구현 검토 경량 (`build_review_light`) | claude:sonnet-5.5:high |
| 구현 검토 고도 (`build_review_complex`) | claude:opus-5.5:high |
| 대화 창 (`dialogue`) | claude:opus-5.5:high |

- 새 모델은 harness의 별칭 한 줄, 새 harness는 항목 하나(필요하면 템플릿 파일 하나)를 더하면 된다.
- 각 역할의 skill(`worker-skills/`)은 금지 목록과 함께 역할 안내문 하나로 묶여 system prompt에 들어가고, harness 자체의 skill 탐색은 꺼 둔다. 그래서 worker는 자기 역할의 skill만 갖는다.
- Claude 모델(Sonnet·Opus)은 pi가 아니라 Claude Code로 돌린다. pi로 Anthropic 구독을 쓰면 요금제 한도가 아니라 추가 사용량(토큰당 과금)으로 청구된다는 경고가 뜨기 때문이다. pi에도 별칭은 남겨 두었다.
- pi worker(GPT)는 전용 설정 폴더 `Runtimes/productforge/harness/pi`를 쓴다.
- blacksmith 자신의 설정(모델, 도구, skill, 기억 끄기 등)과 그 이유는 [hermes/blacksmith/config.json](hermes/blacksmith/config.json)에 있고 `python -m productforge.blacksmith apply`로 적용한다.

## 구성 요소와 소유

- **명세 저장소**: `Vaults/Specs` — 별도 Git 저장소. 프로젝트마다 `spec/`, `questions/`, `decisions/`, `STATUS.md`를 두고, 명세 PR은 이 저장소의 `main`으로 올린다.
- **실행**: Host가 설치한 공유 Temporal(loopback) 위에서 `temporalio-langgraph` 그래프가 돈다. 각 모델은 hc가 띄운 interactive 창에서 일한다.
- **기록**: 실행 기록과 알림 대기열은 `States/Operations/productforge/`에 둔다. Temporal 실행 이력은 별도다.
- **Git**: ProductForge 자체는 `dev/productforge` stream에서 개발한다. 대상이 AgentFabric Operation이면 그 Operation의 stream과 `branch-flow`를, 외부 프로그램이면 그 저장소의 규칙을 따른다.

## 지금 할 수 있는 것

준비된 것: `Vaults/Specs` 저장소(원격 `SpecHub`와 승인 ruleset 포함), `spec-git` skill, `blacksmith` Hermes profile과 실행기 `blacksmith`(프로젝트 루트에서 `blacksmith`로 켜고 들어가기, 들어가기만은 `hc attach blacksmith`, 나오기는 `Ctrl+\`), Host Temporal의 `productforge` namespace와 고정된 실행 환경 버전([config/runtime-binding.json](config/runtime-binding.json)). profile 원본은 [hermes/blacksmith/](hermes/blacksmith/)에 있고 설치·갱신 절차는 `blacksmith-profile` skill이 맡는다.

Discord 알림은 Host 전송 기능과 ProductForge bot으로 보낸다(채널 설정은 `States/Operations/productforge/notify.json`). 알림 문구는 [config/notice-templates.ko.json](config/notice-templates.ko.json)의 한국어 고정 문구에 프로젝트·라운드·건수만 채워 넣은 짧은 한 줄이고, 이 파일만 고치면 문구가 바뀐다.

System 1은 TypeSafe의 System One 모델 Jev(`jev-1.14.0`)이다. 키는 `States/Operations/productforge/typesafe.json`에만 두며 `python -m productforge.system_one set-key`로 입력하고 `check`로 확인한다. TypeSafe 공식 skill은 `.agents/skills/typesafe-ai/`에 그대로 복사해 두었다. 명세 저장소는 GitHub `SpecHub`와 연결되어 있다.

명세 루프와 구현 루프 코드는 `src/productforge/`에 있고, 실행 환경은 `make -C Operations/ProductForge sync`로 `Runtimes/productforge/.venv`에 만든다. blacksmith가 쓰는 절차는 `productforge-mode`·`productforge-runtime`·`productforge-spec`·`productforge-interview`·`productforge-build` skill이다. 실행 결과는 [명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md)과 [경로 확장·구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md)에 있다.

명세 흐름(SPEC.md §3): 새 명세는 전체 골격 → 동작 → 수용 기준의 단계로 한 문서를 키우고, 단계가 끝날 때마다 Opus 대화 창에서 사용자가 방향을 정한다(기록은 `steering/S-<n>.md`). blacksmith는 명세 내용을 직접 다루지 않고 대화 창을 열어 줄 뿐이다. 이미 승인된 명세를 고칠 때는 요청을 경로 0(명세 그대로 구현)~3(새 프로젝트)으로 나누고, System 1(Jev)의 판단을 코드 규칙으로 바꿔 경로를 제안하면 사용자가 확정한다. 구현 루프는 작업별 구현자 창 → 통합 → 점검 → 작업별 검토 → 전체 검토(작업이 하나면 생략) → 인수 기준 평가(명령은 코드가 실행해 출력을 증거로 남기고, 충족 여부는 Sonnet 검토자가 판정)로 진행한다. System 1(Jev)은 그래프 안에서 쓰지 않고, 변경 요청을 받을 때 blacksmith가 경로를 제안하는 도구로만 쓴다.

아직 확인하지 못한 것: Opus 대화 창에서의 실제 방향 지시, SpecHub 명세 PR과 구현 PR, blacksmith가 실제 프로젝트로 처음부터 끝까지 진행한 기록. 순서와 수락 기준은 [PROJECT_STATE.md](PROJECT_STATE.md)에 있다.

사전 실험 결과(interactive 모델 창의 상태 보고, Temporal 위 루프의 장애 복구, Hermes·hc 알림 동작)는 [docs/evidence/2026-11-30-feasibility.md](docs/evidence/2026-11-30-feasibility.md), 기반 준비 결과는 [docs/evidence/2026-11-30-foundation.md](docs/evidence/2026-11-30-foundation.md)에 정리했다. 이는 ProductForge 구현이 동작한다는 증거가 아니다.

## 문서

- 동작 명세: [SPEC.md](SPEC.md)
- 작업 지침: [AGENTS.md](AGENTS.md)
- 진행·계획·증거의 유일한 원장: [PROJECT_STATE.md](PROJECT_STATE.md)
- 정확한 Core pin: [config/core-adoption.json](config/core-adoption.json)
- 설명 페이지: `/productforge/`, `/productforge/wiki/` (원고는 `Sites/productforge/_source/`)
