# 현재 상태

ProductForge는 **SPEC 단계 구현까지** 되어 있습니다. 구현(BUILD) 루프는 아직 없습니다.

| 항목 | 상태 |
|---|---|
| 동작 명세(`SPEC.md`) | 작성됨 |
| 명세 저장소 `Vaults/Specs` | 규칙 작성됨, GitHub `SpecHub`와 연결, 사람 승인 1명 필수 ruleset 적용 |
| `spec-git` skill | 작성됨 |
| `blacksmith` Hermes profile과 실행기 | 설치됨. steer 입력 모드와 상태 보고를 시험 세션에서 확인 |
| Host Temporal `productforge` namespace | 등록됨(보존 720시간). 서비스는 평소 꺼 둠 |
| Discord 알림 | Host 전송 기능 설치, 중복 방지 확인. 알림은 `config/notice-templates.ko.json`의 한국어 고정 문구에 값만 채우며, 진행 막대·라운드·단계·경과 시간과 각 단계가 직접 쓴 한국어 요약을 함께 보여 줌. 실제 명세 라운드와 거시 검토에서 발송 확인 |
| System 1(TypeSafe Jev `jev-1.14.0`) | 키를 `States/Operations/productforge/typesafe.json`에만 보관하고 실제 키로 API 인증 확인. 질문 요청은 아직 보내지 않음 |
| 명세 작성 루프(`spec_round`)·거시 검토·제출 조건 검사 | 구현. 실제 모델 창으로 한 라운드 `ready`, 거시 검토 통과, Worker 강제 종료 후 실행 중인 창에 다시 붙어 완료까지 확인 |
| blacksmith가 실제 프로젝트를 처음부터 PR까지 진행 | 아직 실행하지 않음 |
| 구현 루프(`build_segment`) | 미구현 |

근거는 [기반 준비 결과](docs/evidence/2026-11-30-foundation.md)와 [명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md)에 있습니다. 진행과 다음 작업, 수락 기준, 증거의 유일한 원장은 [PROJECT_STATE.md](PROJECT_STATE.md)입니다. 이 페이지는 설명이며 별도의 상태 원장이 아닙니다.
