# ProductForge 개요

ProductForge(`productforge`)는 사용자의 아이디어를 **승인된 명세**로 만들고, 그 명세를 **검증된 구현**으로 옮기는 기획·구현 에이전트 workflow Operation입니다. 대상은 AgentFabric Operation일 수도, 외부 프로그램일 수도 있습니다. 사용자는 의도와 설계(큰 그림)를 정하고 마지막 승인을 맡으며, 그 사이의 세부 작성·검증·구현은 정해진 조건 안에서 자동으로 진행되도록 만들었습니다.

ProductForge는 워크플로 실행, 별도 명세 저장소(`Vaults/Specs`), 실행 기록과 알림 대기열(`States/Operations/productforge/`)을 소유합니다. 대상 프로그램의 소스 코드, State, 릴리스 결정은 대상 쪽에 남깁니다([SPEC.md](SPEC.md), [AGENTS.md](AGENTS.md)).

> [!status] 구현된 것과 실제로 확인한 것
> - **소스에 구현됨**: 지금의 명세 흐름(revision 2)인 개요(Outline) 워크플로, 주기(Cycle) 워크플로, 범위 지정 실행(`focused`·`micro`), 기능별 검토 루프, 명세 기록과 자동 생성 `STATUS.md`, `(프로젝트, 주기, 기능)`별 Discord 스레드, `blacksmith`의 절차, 구현 루프([[spec-loop]], [[runtime]]).
> - **시험으로 확인함**: 단위 시험과 Temporal 시험 환경의 워크플로 시험(모의 응답과 임시 Git 저장소 기준)이 있습니다. 시험 통과는 실제 운영에서 동작한다는 증거가 아닙니다.
> - **새 기능 루프·범위 지정 실행에서 아직 확인하지 않음**: 실제 모델 창을 띄워 `focused`·`micro` 주기와 `(프로젝트, 주기, 기능)`별 Discord 스레드 전송을 실행하고 토큰 사용량과 처리 시간을 재는 일([PROJECT_STATE.md](PROJECT_STATE.md)).
> - **이전 방식(revision 1) 때 실제로 확인함**: 구현 루프, 모델 창 재접속, Temporal 재시작 복구, 한국어 알림 발송 같은 바탕 기능([[status]]).

## 한눈에 보는 흐름

```text
아이디어 또는 GitHub 이슈
   |   (아이디어가 덜 익었을 때만) Intake: blacksmith와 대화 → brief.md
   v
Outline        큰 그림 작성 → 형식 검사 → 초안 PR
   |
Outline 검토   사용자가 읽고 수정 지시(횟수 제한 없음) 또는 승인
   |  승인
   v
Cycle 반복     기능별 [상세 작성] → 찾기와 수정 → 읽기 전용 검토
               검증한 커밋만 병합 → 통합 검토 → 제출 조건 검사
   |  수렴
   v
명세 PR 검토   사람이 GitHub에서 승인·merge
   |  구현을 직접 요청
   v
BUILD          작업 나누기 → 구현 → 점검·검토·수용 기준 평가 → 구현 PR
```

글로 풀면 다음과 같습니다.

1. **정리(선택)**: 아이디어에 근거나 참고 자료가 부족할 때만 `blacksmith`와 대화해 `brief.md`를 만듭니다. 설명이 충분한 GitHub 이슈가 있으면 건너뜁니다.
2. **개요(Outline)**: 사용자가 사람이 읽기 쉽게 나눈 개요(`spec/index.md`)를 출발점으로 기능별 개요·설계 선택·공유 계약·기능 지도를 읽고 의도와 설계를 확정합니다([[spec-docs]]). 기존 개요를 일부만 고칠 때는 계획된 본문만 수정하고, 새 프로젝트 첫 개요나 구조 추가·전면 개편·기존 구조의 계층형 이전만 명시적 승인을 받아 전체 흐름으로 씁니다.
3. **주기(Cycle)**: 개요를 승인하면 `blacksmith`가 고정한 편집·검증 범위(`scope`)에 적힌 기능만 최대 4개까지 동시에 실행합니다. 범위 지정(`focused`·`micro`)에서는 전체 문제 찾기를 생략하고, 특히 단일 기능 `micro` 수정은 개요와 문제 찾기 없이 수정·독립 검토·구조 검사만 거칩니다. 이전 승인에서 통과했고 변경이 없는 기능 기록은 조건(요구사항 구간과 검증 지문)이 맞으면 재사용합니다. 범위 지정 실행은 한 번에 끝나며 자동 후속 주기를 돌리지 않습니다. 명시적으로 승인된 전체 흐름만 멈출 이유가 없을 때 다음 주기를 스스로 시작합니다([[spec-loop]]).
4. **승인**: 모든 조건과 제출 조건 검사(gate)를 통과하면(수렴) 초안 PR을 검토 대기로 바꿉니다. 승인과 병합은 사람만 합니다.
5. **구현(BUILD)**: 병합된 명세 커밋을 지정해 사용자가 요청할 때만 시작하며, 명세 주기와 마찬가지로 최대 4개 작업을 동시에 실행합니다([[build-loop]]).

## 역할과 실행기

ProductForge는 한 모델에 모든 일을 맡기지 않고 역할을 고정해 나눕니다. 모델은 `hc`가 띄운 interactive 창에서 새 세션으로 일하며, 검토자는 자신이 작성한 결과를 검토하지 않습니다([SPEC.md](SPEC.md), [역할별 실행기](config/executors.json)).

| 역할 | 실행기 | 맡은 일 |
|---|---|---|
| 관리자(`blacksmith`) | Hermes profile, GPT-6.2 Sol high | 사용자와의 모든 대화, 입력 분류, 워크플로 시작과 결과 보고. 사용자가 한 말의 기록만 쓰고 명세 본문·제품 코드·승인은 쓰지 않습니다. |
| 개요·상세 작성(`spec_draft_full`) | Antigravity, Gemini 4 Neon xhigh | 개요를 쓰고 고칩니다. 주기에서는 상세 작성이 필요한 기능만 상세 동작·수용 기준·확인 방법을 씁니다. |
| 문제 찾기·수정(`spec_feature_fixer`) | `pi`, GPT-6.2 Sol high | 처음 한 번 문제를 찾아 같은 호출에서 고칩니다. 검토 실패 뒤에는 열린 지적만 수정합니다. |
| 기능 검토(`spec_issue_review`) | Claude Code, Sonnet 5.5 high | 기능 파일을 읽기 전용으로 검토해 통과·실패를 판정합니다. |
| 통합 검토(`spec_macro_review`) | Claude Code, Opus 5.5 high | 합친 명세 전체가 사용자의 의도를 충족하고 기능끼리 충돌하지 않는지 봅니다. |
| 구현(`build_light`, `build_standard`, `build_complex`) | 경량: Hydrogen high / 일반: Neon medium 또는 GPT-6.2 Sol high / 고도: Neon xhigh 또는 GPT-6.2 Sol xhigh | 배치 계획이 작업마다 난이도를 정하고, 각자의 작업 worktree에서 구현합니다. 일반 역할은 병합 충돌 해결도 맡습니다. |
| 구현 검토(`build_review_light`, `build_review_complex`) | Claude Code, Sonnet 5.5 high / Opus 5.5 high | 작업별 검토, 통합 검토, 수용 기준 판정. |
| System 1 | TypeSafe System One 모델 Jev(`jev-1.14.0`) | 승인된 명세를 바꾸는 요청의 크기를 제안할 때만 쓰는 **도구**입니다. 코드가 답을 제안으로 바꾸고 사용자가 확정합니다. |
| 승인자 | 사용자의 사람 GitHub 계정 | 명세 PR과 구현 PR을 승인·병합합니다. 기계 계정 `IridiumScape`는 승인하지 않습니다. |

배정과 skill 고정 방법은 [[runtime]]의 "역할 배정과 skill 고정"에 있습니다.

## 사용자가 어디서 무엇을 하는가

ProductForge는 별도의 사용자용 CLI나 웹 콘솔, Discord 조작 버튼을 두지 않습니다([SPEC.md](SPEC.md)).

| 공간 | 사용자가 하는 일 |
|---|---|
| Herdr App(모바일 포함)의 `blacksmith` 대화 | 아이디어 정리, 개요 수정 지시와 승인, 질문에 답하기, 추가 요청, 구현 요청, 보류와 재개. 모든 대화가 여기서 이뤄집니다. |
| GitHub | 초안 PR에서 명세를 읽고, 검토 대기 PR을 승인·병합합니다. 구현 PR도 같습니다. |
| Discord(읽기 전용 알림) | 진행 상황, 멈춘 이유, PR 링크를 받아 봅니다. 아무것도 조작하지 않습니다. |

## 이 위키의 구성

- [[scenario]]: 처음 쓰는 사람을 위한 따라 하기 예시
- [[flow]]: 모드 판정, 입력 분류(라우터), 승인된 명세를 바꾸는 세 단계
- [[spec-loop]]: 개요 워크플로, 주기, 기능 루프, 명세 기록, `STATUS.md`, 제출 조건
- [[spec-docs]]: 네 단계 읽기 층으로 나눈 명세 문서 구조, 역할별 작성 범위, 기존 구조 이전 방식
- [[build-loop]]: 승인된 명세에서 구현 PR까지
- [[runtime]]: Temporal, 등록된 워크플로, 깨우기, 모델 창, 알림 스레드
- [[status]]: 구현·시험·실제 실행을 구분한 현황
- [[redesign]]: 이전 방식(revision 1)에서 무엇이 왜 바뀌었는지

## 근거 문서

이 위키는 아래 공개 근거 파일만 링크합니다. 사람용 요약은 [README.md](README.md), 동작 계약은 [SPEC.md](SPEC.md), 소유권과 작업 규칙은 [AGENTS.md](AGENTS.md), 진행·수락 기준·증거의 유일한 원장은 [PROJECT_STATE.md](PROJECT_STATE.md)입니다.

{{sources}}
