# 현재 상태

> [!note] 현재 방식(revision 1) 설명
> 이 페이지의 구현·실행 현황은 지금의 **revision 1**에 관한 것입니다. 아직 구현하지 않은 개편(revision 2) 계획은 [[redesign|개편 계획]]에 있습니다. [SPEC.md](SPEC.md)는 개편 목표를 기준으로 하므로 이 페이지의 설명과 다를 수 있습니다.

ProductForge는 **명세 루프와 구현 루프가 모두 구현**되어 있고, 시험용 저장소에서 실제 모델 창으로 실행해 보았습니다. 실제 프로젝트를 처음부터 끝까지 진행한 기록은 아직 없습니다.

| 항목 | 상태 |
|---|---|
| 동작 명세(`SPEC.md`) | 작성됨. 명세 단계·방향 지시·변경 경로까지 포함 |
| 명세 저장소 `Vaults/Specs` | 규칙 작성됨, GitHub `SpecHub`와 연결, 사람 승인 1명 필수 ruleset 적용. 방향 지시·단계·변경 기록 형식 추가는 SpecHub 반영 대기 |
| `blacksmith` Hermes profile과 실행기 | 설치됨. `hc attach blacksmith`로 들어가고, Hermes가 터미널 프로그램 자체로 실행됨. 켜기·끄기·대화 이어가기 확인 |
| Host Temporal `productforge` namespace | 등록됨(보존 720시간). 서비스는 평소 꺼 둠. 실행 중 재시작 복구 확인 |
| Discord 알림 | 한국어 고정 문구에 값만 채우고, 진행 막대·단계·경과 시간·단계 요약을 보여 줌. 시작 알림은 꺼 둠 |
| System 1(TypeSafe Jev `jev-1.14.0`) | 키는 `States/Operations/productforge/typesafe.json`에만 보관. 변경 경로를 제안하는 도구로만 사용(실제 요청 확인). 구현 단계의 인수 기준은 Sonnet 검토자가 판정 |
| 명세 루프(`spec_round`)·거시 검토·제출 조건 검사 | 실제 모델 창으로 실행 확인 |
| 명세 단계·방향 지시 | 레벨 0 라운드와 `STEER` 판정 확인. 실제 대화 창 방향 지시는 아직 실행하지 않음 |
| 변경 경로 0~3 | System 1 판정, 경로 0 구현, 경로 1 변경(질문으로 멈춤과 승인 요청 준비 완료) 확인 |
| 구현 루프(`build_segment`) | 작업 2개 구간과 경로 0 작업 1개 구간 실행 확인 |
| 역할 배정과 skill 고정 | 소유자 배정 적용. harness마다 역할 skill만 갖는지 확인하고, Antigravity·pi·Claude Code 역할로 작업 2개 구간을 끝까지 통과 |
| blacksmith 설정 | 추적 설정 적용(모델 `gpt-6.2-sol`, 도구 5가지, Manager skill만, 기억 끔). 적용 후 검사 차이 없음 |
| 실제 프로젝트를 처음부터 PR까지 진행 | 아직 실행하지 않음 |

근거는 [기반 준비 결과](docs/evidence/2026-11-30-foundation.md), [명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md), [경로 확장과 구현 루프 실행 기록](docs/evidence/2026-12-01-flow-and-build.md), [역할 배정·skill 고정·blacksmith 설정 기록](docs/evidence/2026-12-02-executors-and-skills.md)에 있습니다. 진행과 다음 작업, 수락 기준, 증거의 유일한 원장은 [PROJECT_STATE.md](PROJECT_STATE.md)입니다. 이 페이지는 설명이며 별도의 상태 원장이 아닙니다.
