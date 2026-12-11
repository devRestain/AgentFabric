# ProductForge

ProductForge는 사용자의 아이디어를 **승인된 명세**로 만들고, 그 명세를 **검증·통합된 구현**으로 옮기는 기획·구현 에이전트 workflow Operation이다. 대상은 AgentFabric Operation일 수도, 외부 프로그램일 수도 있다. 동작의 기준은 [SPEC.md](SPEC.md) 2판(revision 2)이다.

> **현재 상태:** 아래 흐름은 소스에 구현되어 있다. 이전 실행으로 새 아웃라인 구조와 기능별 루프를 검증한 것은 아니다. 실제 확인 범위와 남은 일은 [PROJECT_STATE.md](PROJECT_STATE.md)를 참고한다.

## 어떻게 일하는가

사용자는 Herdr App(모바일 포함)에서 `blacksmith`와 대화해서 작업을 진행한다. 승인과 병합만 GitHub에서 사람 계정으로 한다. 사람의 손은 의도와 설계(아웃라인 검토, 최종 PR 승인)에 모으고, 상세 작성·기능별 검증·통합 검토·구현은 자동으로 진행한다.

프로젝트 루트에서 `blacksmith`를 실행하면 세션을 켜고 접속한다. 이미 켜져 있으면 `hc attach blacksmith`로 접속하고, `Ctrl+\`로 세션을 끄지 않고 빠져나온다. 다시 켜면 그 프로젝트 루트의 마지막 세션을 이어 간다.

`blacksmith`는 사용자의 창구이자 분류기다. 모든 대화를 직접 맡아 요청을 분류하고, 실행을 제안해 확인받은 뒤 등록된 workflow를 시작하고 결과를 보고한다. 직접 적는 것은 **사용자가 한 말의 기록**(`brief.md`, 지시, 질문 답변과 결정)이며, 그 밖에 구현 중 돌아온 질문의 파일화와 구현 계획 데이터를 쓴다. 명세 본문·제품 코드·승인은 쓰지 않고, 반복 작업을 스스로 돌리지도 않는다.

### 흐름

1. **아이디어 정리(선택):** 아이디어가 덜 여물었거나 근거 자료가 없을 때만 대화해서 `brief.md`를 만든다. 내용이 충분한 GitHub issue 같은 자료가 있으면 바로 아웃라인으로 간다.
2. **아웃라인** (`SpecOutlineWorkflow`): 검토용 개요와 설계 선택, 공유 계약, 용어, 기능 뼈대와 REQ 대역을 쓰고 형식을 점검한다. 첫 아웃라인부터 명세 저장소에 초안(draft) PR을 연다.
3. **아웃라인 검토(사람, 횟수 제한 없음):** 사용자가 읽고 수정을 지시하거나 승인한다. 이 승인은 기록일 뿐 GitHub 승인이 아니다.
4. **사이클** (`SpecCycleWorkflow`): 상세 작성 대상과 검증 대상을 따로 정해 기능별 작업을 병렬로 시작한다(기본 8개, 소유자가 변경 가능). 통과한 정확한 커밋만 병합한 뒤 Opus가 통합 검토하고, 제출 조건 검사 결과와 사이클 기록, `STATUS.md`를 남긴다.
   - 기능별 루프(`SpecFeatureWorkflow`, `spec_feature`)의 각 작업은 필요한 파일만 담은 작업 폴더에서 실행한다. 필요한 기능만 Neon이 상세를 쓰고, GPT가 한 번 문제를 찾아 그 자리에서 고친다. Sonnet은 읽기 전용으로 검증한다. 실패하면 GPT가 열린 지적만 고치고 다시 검토한다(기본 5회, 소유자가 변경 가능).
   - 다음 사이클은 묻지 않고 자동으로 이어진다. 아웃라인 수준의 지적, 막는 질문, 진전 없음, 사이클 한도(기본 3, 소유자가 변경 가능), 실행 오류가 있으면 멈추고 사용자에게 알린다. 조정 요청은 언제든 다음 사이클에 예약할 수 있다.
5. **수렴과 승인:** 제출 조건 다섯 가지를 모두 만족하면 초안 PR을 검토 대기로 바꾸고, 사람이 승인·병합할 때까지 기간 제한 없이 기다린다.
6. **구현** (`BuildSegmentWorkflow`): 사용자가 승인된 명세의 정확한 commit(`Specs@<sha>`)에 대해 구현을 요청해야 시작한다. 작업별 구현자 창 → 통합 → 점검 → 작업별 검토 → 전체 검토(작업이 하나면 생략) → 인수 기준 평가(명령은 코드가 실행해 출력을 증거로 남기고, 충족 여부는 Sonnet 검토자가 판정) 순서다. 구현 중 명세 결함이 드러나면 질문으로 남기고 명세 수정과 새 승인으로 돌아간다.

### 단계(Mode)

Mode는 대화 기억이 아니라 명세 저장소의 기록과 PR 상태에서 매번 계산한다(우선순위와 정확한 조건은 SPEC.md §3).

| Mode | 뜻 |
|---|---|
| `PARKED` | 보류 중 |
| `INTERVIEW` | 막는 질문에 답이 필요 |
| `PENDING` | 명세 PR 승인 대기 |
| `APPROVED` | 명세 승인 완료. 구현이나 변경 요청을 기다림 |
| `OUTLINE_REVIEW` | 아웃라인 검토 |
| `READY` | 수렴함. 승인 요청 준비 완료 |
| `HALTED` | 자동 진행이 멈춤 |
| `CYCLE` | 상세 작성·검증 사이클 |
| `INTAKE` | 아이디어 정리 |

`BUILD`는 기록만으로는 들어가지 않으며 사용자의 명시적 요청(또는 이미 진행 중인 구현)이 있어야 한다.

### 승인된 명세를 바꿀 때

System 1(Jev)의 판단을 코드 규칙으로 바꿔 아래 세 수준 중 하나를 제안하면 사용자가 확정한다. 명세가 바뀌면 항상 새 사람 승인이 필요하다.

| 수준 | 언제 | 경로 |
|---|---|---|
| 명세 변경 없음 | 기존 인수 기준이 이미 원하는 동작을 정의(버그)하거나 보이는 동작이 그대로 | 바로 구현 |
| 상세 수준 | 공유 계약·기능 목록·REQ 대역·용어는 그대로이고 기능 동작이나 인수 기준만 변경 | 해당 기능을 지정해 조정 예약 후 사이클 |
| 아웃라인 수준 | 새 기능, 구조 재설계, 공유 계약·용어·REQ 대역 변경 | 아웃라인 → 검토 → 사이클 |

## 기다림, 알림, 프로젝트 전환

- **깨우기:** `blacksmith`는 workflow를 시작하면 그 결과를 기다리는 `temporal workflow result` 창을 자기 hc 자식으로 띄우고 차례를 끝낸다. workflow가 끝나면 창의 종료 알림이 다음 차례를 연다. 알림은 보고일 뿐이라 결과와 기록을 직접 확인한다. 모델이 일하는 창은 workflow가 띄우며 종료 알림을 보내지 않는다(`--no-notify`).
- **Discord:** ProductForge 전용 bot이 상태만 알리고 조작은 받지 않는다. 프로젝트·사이클·구현 알림은 주 채널로, 기능 검증 알림은 (프로젝트, 기능)마다 하나인 thread로 보낸다. 문구는 [config/notice-templates.ko.json](config/notice-templates.ko.json)의 한국어 고정 문구이며 이 파일만 고치면 바뀐다. 채널 설정은 `States/Operations/productforge/notify.json`, thread 대응표는 같은 폴더의 `notify-threads.json`이다.
- **한 번에 한 프로젝트:** 실행 중인 workflow가 없을 때만 보류(`park`)하고, 새 대화 세션(`/new`)에서 다른 프로젝트로 넘어간다. 재개에 필요한 맥락은 모두 파일에 있고 `STATUS.md`의 재개 지점부터 이어 간다.

## 역할 배정과 skill 고정

workflow에서 어떤 역할을 어떤 harness·모델·effort가 맡고, 어떤 skill을 쓰거나 쓰지 않는지는 [config/executors.json](config/executors.json)에 적는다(`<harness>:<model>:<effort>` 표기). Manager인 `blacksmith`는 GPT-6.2 Sol high다.

| 역할 | 배정 |
|---|---|
| 아웃라인·상세 작성 (`spec_draft_full`) | antigravity:neon:xhigh |
| 기능 이슈 발견·수정 (`spec_feature_fixer`) | pi:gpt-6.2-sol:high |
| 기능 검토 (읽기 전용, `spec_issue_review`) | claude:sonnet-5.5:high |
| 통합 검토 (`spec_macro_review`) | claude:opus-5.5:high |
| 구현 경량 (`build_light`) | antigravity:hydrogen:high |
| 구현 일반 (`build_standard`) | antigravity:neon:medium / pi:gpt-6.2-sol:high |
| 구현 고도 (`build_complex`) | antigravity:neon:xhigh / pi:gpt-6.2-sol:xhigh |
| 구현 검토 경량 (`build_review_light`) | claude:sonnet-5.5:high |
| 구현 검토 고도 (`build_review_complex`) | claude:opus-5.5:high |

- 새 모델은 harness의 별칭 한 줄, 새 harness는 항목 하나(필요하면 템플릿 파일 하나)를 더하면 된다.
- 각 역할의 skill(`worker-skills/`)은 금지 목록과 함께 역할 안내문 하나로 묶여 system prompt에 들어가고, harness 자체의 skill 탐색은 꺼 둔다. 그래서 worker는 자기 역할의 skill만 갖는다.
- Claude 모델(Sonnet·Opus)은 Claude Code로만 돌린다. pi로 Anthropic 구독을 쓰면 요금제 한도가 아니라 추가 사용량(토큰당 과금)으로 청구된다는 경고가 뜨기 때문이다.
- 기능별 작업 지시문은 작업 폴더 밖의 다른 기능, 명세 저장소, Git 이력 등을 열지 말라고 한다. 다른 기능 내용이 섞이거나 토큰을 낭비하지 않기 위한 규칙이며, 접근을 막는 보안 장치가 아니다. 각 harness는 평소 설정과 인증을 쓴다. pi worker는 `Runtimes/productforge/harness/pi` 설정을 쓰며, 구현에서도 저장소 지침을 자동으로 읽지 않는다(`--no-context-files`).
- System 1은 TypeSafe의 System One 모델 Jev(`jev-1.14.0`)이다. 승인된 명세의 변경 수준을 제안하는 도구로만 쓰고, 그래프 안에서 돌거나 통과 여부를 정하지 않는다. 키는 `States/Operations/productforge/typesafe.json`에만 두며 `python -m productforge.system_one set-key`로 입력하고 `check`로 확인한다.
- 1판의 대화 창(`dialogue`) 역할, 수준별 명세 workflow, `levels/`·`steering/`·`changes/` 기록은 2판에서 폐기 대상이다. 새 실행에는 쓰지 않고 기존 기록은 이력으로 남긴다.

## 어디에 무엇이 있나

| 대상 | 위치 |
|---|---|
| 명세 저장소 | `Vaults/Specs` (별도 Git 저장소. Git 작업은 `spec-git` skill) |
| workflow·그래프·기록 처리 코드 | `src/productforge/`, 테스트는 `tests/` |
| Manager 절차 | `.agents/skills/`의 `productforge-mode`·`-interview`·`-spec`·`-build`·`-runtime` |
| worker 역할 skill | `worker-skills/` |
| `blacksmith` 설정·런처 원본 | [director/blacksmith/](director/blacksmith/) (설치·갱신은 `blacksmith-profile` skill) |
| 실행 환경 | `Runtimes/productforge/.venv` (`make -C Operations/ProductForge sync`) |
| 실행 기록, 구현 계획, 알림 대기열 | `States/Operations/productforge/` (Temporal 실행 이력은 별도) |
| 공유 Temporal 연결 정보 | [config/runtime-binding.json](config/runtime-binding.json) |

명세 저장소의 프로젝트 폴더는 다음처럼 생겼다.

```text
<project>/
  brief.md                         아이디어 정리(선택)
  spec/index.md                    사람이 읽는 전체 개요(L1, 새 프로젝트 기준)
  spec/map.md                      기계용 기능 지도와 REQ 대역(L3)
  spec/choices.md                  설계 선택(L2)
  spec/ontology.md                 용어와 관계(L2)
  spec/contracts/                  공유 규칙 요약(`index.md`)과 세부 규칙(`<name>.md`)
  spec/background/                 배경·근거 문서(선택)
  spec/features/<fid>/             기능 폴더: 개요(`index.md`), 요구사항(`requirements.md`), 세부 사실(`details/<name>.md`)
  directions/D-<n>.md              사용자 지시
  cycles/C-<n>.md                  사이클 기록
  questions/Q-<n>.md               질문
  decisions/ADR-<n>.md             결정
  STATUS.md                        코드가 기록에서 생성(손으로 쓰지 않음)
```

새 프로젝트의 명세는 읽는 순서에 따라 네 층으로 나눈다. `spec/index.md`는 사람이 전체 방향을 빠르게 파악하는 개요(L1)이고, 기능별 `index.md`·`choices.md`·`ontology.md`·`contracts/index.md`·`background/`는 한 주제씩 쉬운 말로 풀어 쓴 설명(L2)이다. `spec/map.md`와 기능별 `requirements.md`는 기계용 계약(L3)을 담고, 구체적인 값·형식·경로·근거는 `details/<name>.md`와 `contracts/<name>.md`(L4)로 내려 보낸다.

명세 문서, `brief.md`, `STATUS.md`는 기술 용어와 고유명사를 빼고 쉬운 한국어로 쓴다. 기존 `legacy`(`index.md`에 `## 공유 계약`·`## 기능 지도`, `features/<fid>.md`)와 `split`(`contracts.md`, `features/<fid>.md`) 구조는 그대로 유효하며, 소유자가 `outline_revise`로 계층형 이전을 명시하고 승인한 경우에만 전체 모드 아웃라인(`layout_migration: "layered"`)으로 옮긴 뒤 전체 검증 사이클(상세 작성은 기존 대상 범위에 한해 실행)을 실행한다. 기능 지도·설계 선택·공유 계약·배경·용어는 아웃라인만 고치고, 상세 작성과 GPT 수정은 자기 기능 폴더(`spec/features/<fid>/`, 기존 구조는 `spec/features/<fid>.md`)만 고치며, 검토자는 본문을 고치지 않는다.

ProductForge 자체는 `dev/productforge` stream에서 개발한다. 대상이 AgentFabric Operation이면 그 Operation의 stream과 `branch-flow`를, 외부 프로그램이면 그 저장소의 규칙을 따른다.

## 확인된 것과 확인되지 않은 것

**1판에서 라이브로 확인한 기반**(2판 동작의 증거는 아니다):

- `Vaults/Specs`와 원격 `SpecHub`, 사람 승인을 요구하는 ruleset, Host Temporal의 `productforge` namespace, Discord 알림 전송 — [기반 준비](docs/evidence/2026-11-30-foundation.md)
- 1판 명세 루프, Worker 중단 후 이어 하기 — [명세 루프 첫 실행](docs/evidence/2026-11-30-spec-loop.md)
- 구현 루프와 Temporal 재시작 후 이어 하기 — [경로 확장·구현 루프](docs/evidence/2026-12-01-flow-and-build.md). 구현 루프의 골격은 2판에서도 같지만, 바뀐 깨우기·알림 방식으로는 실행하지 않았다.
- 역할별 실행기와 skill 고정, `blacksmith` 설정 적용 — [실행기와 skill](docs/evidence/2026-12-02-executors-and-skills.md)
- 이전 `blacksmith` 접속 방식 — [접속 방식 기록](docs/evidence/2026-12-02-blacksmith-access.md)

**새 기능별 루프를 라이브로 적용하기 전:** 소유자가 정한 무실행 경계에서 Worker와 `blacksmith` 설정, 명세 저장소 계약, Host 알림과 bot의 스레드 권한을 확인한다. 이전 실행 결과를 새 루프의 검증으로 보지 않는다.

설계 전의 사전 실험(interactive 모델 창의 상태 보고, Temporal 위 반복의 장애 복구, Hermes·hc 알림 동작)은 [feasibility 기록](docs/evidence/2026-11-30-feasibility.md)에 있으며, 이것도 구현이 동작한다는 증거는 아니다.

## 문서

- 동작 명세: [SPEC.md](SPEC.md)
- 작업 지침: [AGENTS.md](AGENTS.md)
- 진행·계획·증거의 유일한 원장: [PROJECT_STATE.md](PROJECT_STATE.md)
- Core 계약 채택 범위: [config/core-adoption.json](config/core-adoption.json) — `kernel`과 `exops`의 발신 알림 역할(`notify`)만 `^1.0` 범위로 사용한다.
