# KnowledgeOS Work 3 일회성 Mac 전환 실행 프롬프트

이전 바인딩이 설치된 **실제 운영 Mac**에서 Owner와 함께 한 번만 실행한다. 일반 업데이트, 최초 설치, 개발 서버 검증용이 아니다. 대상은 **Core 1.6.0 / work 3.1.0 / pi 1.10.0**이다. 이 파일을 읽거나 저장하는 것만으로는 어떤 변경도 승인되지 않는다.

## 사용 방법

Mac의 실제 배포 체크아웃에서 agent를 열고 요청한다.

> `Operations/KnowledgeOS/.agents/prompts/owner-cutover-work3.md`를 읽고 이 Mac의 KnowledgeOS 전환을 진행해줘. 배포할 승인된 ref 또는 전체 commit SHA는 `<대상>`이야. 각 단계에서 바뀔 항목을 보여주고 내 승인을 받아줘.

## 실행 프롬프트

```text
현재 운영 Mac에서 아래 순서로 전환하라. 각 단계에서 읽기 전용 확인 결과와
변경 대상·효과를 먼저 보여주고, 표시된 변경을 Owner가 명시적으로 승인한
뒤에만 실행하라. 앞 단계의 승인, 일반 업데이트 승인, 로컬 배포 자체에 대한
승인으로 별도 작업까지 진행하지 마라. 확인 근거 또는 승인이 없으면 중단하라.
저장소와 KnowledgeOS의 AGENTS.md 및 아래 운영 근거를 읽어라. 이전 쪽의
조작은 이전 리비전의 절차를, 새 쪽의 조작은 승인 SHA의 절차를 따른다.

[1. 대상과 현재 상태 확인 — fetch는 별도 승인]
- macOS의 기존 서비스인지, 현재 checkout이 clean인 실제 배포 checkout인지
  확인하라. task worktree, dirty checkout, 승인 대상과 다른 배포 브랜치,
  divergent history면 그대로 두고 중단하라. 브랜치를 바꾸지 마라.
- 실제 LaunchAgent label/plist, Owner/Temporal 실행 상태, 절대 경로 R/CFG,
  Runtime/State/Vault 및 pi agent 디렉터리를 확인하라. 경로가 겹치거나
  등록과 설정이 다르면 추측하지 마라. 이전 Temporal address/namespace/queue와
  런타임 바인딩, 인입 경로 및 스케줄/잡 상태를 구분해 기록하라.
- Owner가 승인한 remote/ref만 fetch하라. 이전 HEAD와 목표 전체 SHA를 고정하고
  fast-forward 가능 여부와 승인 SHA의 Core manifest/work 버전, KnowledgeOS,
  OperationKit 및 관련 Host 변경을 검토하라. 이후 움직인 ref가 아니라 그 SHA만
  사용하라. 버전이나 필요한 절차가 다르면 다시 승인을 받기 전 진행하지 마라.

[2. 이전 바인딩 배수 및 C2 정리 — 인입/잡 중단, C2 처분, Owner 중지를 각각 승인]
- 새 인입(Thin Client/콘솔·자동화·InterOp 등)과 예약/수동 잡을 실제로 막고
  이전 상태와 복원 계획을 기록하라. 배수에 필요한 읽기 및 승인된 C2 처분만
  허용하라. 멈춘 Owner를 배수 목적으로 다시 기동해야 한다면, 부작용을 억제할
  방법을 확인하고 이전 바인딩 기동을 별도로 승인받아라.
- knowledgeos-owner §1의 배수 조건을 확인하라. 이전 Temporal address와
  namespace에서 실제 이전 task queue의 열린 실행을 모두 조회하라(예: Temporal
  CLI workflow list에서 ExecutionStatus = 'Running' 및 실제 TaskQueue 필터).
  Work뿐 아니라 Action도 포함하라. State에서도 admitted/running Work·요청,
  처리 중인 Action과 해소되지 않은 in-flight dispatch가 없는지 대조하라.
  조회 실패·누락과 0건은 다르다. 서비스 중지 자체는 배수 증거가 아니다.
- 대기 중인 C2 preview는 별도로 열거하고 Owner가 항목별로 정한 적용 또는
  취소/종료를 이전 바인딩에서 처리하라. 적용으로 생기는 Vault 쓰기는 그
  항목의 명시적 승인이 필요하다. 새 바인딩에서는 이전 preview를 적용하거나
  knowledgeos.work.v1 이력을 재생하지 마라. 이미 terminal인 unknown과 보존된
  응답은 증거로 남기고 효과를 다시 수행하지 마라.
- 모두 정리된 뒤 배수를 재확인하고, 아직 실행 중인 Owner만 운영 스킬 §6으로
  정상 종료하라. 종료와 추가 인입 없음이 확인되어야 다음으로 간다. Temporal과
  Docker는 이 작업에서 업그레이드하거나 중지하지 마라.

[3. 복구 백업 및 이전 Experience 동결 — 백업과 큐 변경을 각각 승인]
- checkout을 바꾸기 전에 운영 스킬 §0에 따라 State와 Runtime을 Git 추적 대상
  및 Vault 밖의 로컬 비공개 위치에 복구 가능하게 백업하라. 권한·백업 결과·복구
  범위를 확인하라. 로그인 링크를 따라가거나 자격증명 내용을 읽거나 복제하지
  마라. 별도 자격증명 복구가 필요하면 Owner에게 맡겨라. 백업이 확인되지 않으면
  큐, 소스, Runtime을 바꾸지 마라.
- C-D13: 이전 State의 C9 큐에서 Core Experience profile 표기가 없는 이전
  후보/큐 항목을 식별하라. 없으면 0건으로 기록한다. 있으면 원본을 비공개로
  동결하고 대상·개수·digest를 확인하라. 활성 큐에서의 격리 또는 제거는 목록과
  안전한 방법을 Owner가 승인한 경우에만 수행하라. 확인할 수 없는 형식은 추측해
  수정하지 마라. 표기를 나중에 붙이거나 재전송하지 마라. 동결본은 향후 형식에
  맞게 재구성할 테스트 자료일 뿐이다. terminal unknown/응답은 보존한다.

[4. Hermes 기록 보존 및 Mac 설치 퇴역 — 보존, 퇴역, 삭제 범위를 각각 승인]
- 운영 스킬 §4와 LemnosIsland AGENTS.md의 Preference layer를 따른다. Mac의
  KnowledgeOS Hermes 역할 프로필 대화 기록을 변경 없는 confidential L0 복사본과
  digest manifest로 보존하고 검증하라. Owner가 지정한 비공개 보관 위치와 관리
  주체를 확인하라. 자격증명과 cache는 제외한다. LemnosIsland 수신기로 보내거나
  개인 세션으로 범위를 넓히지 마라.
- 보존이 확인된 다음에만 host-provision의 Retiring a previous Hermes install
  절차를 Mac의 실제 서비스에 적용하라. 해당 Hermes 서비스만 중지·비활성화하고
  확인하라. 비공개 설치 archive가 검증되기 전에는 삭제하지 마라. 실제 설치와
  일치하는 승인된 Hermes 홈·Runtime/launcher 및 이전 역할 프로필만 정리하라.
  다른 서비스나 개인 Hermes 설정은 이 전환 범위가 아니다.

[5. 소스와 Runtime 갱신 — fast-forward 및 venv 동기화 승인]
- Owner가 중지된 상태에서 검토한 SHA로만 fast-forward pull하라. 이미 승인된
  fetch로 그 SHA를 받아 두었다면 그 SHA로 fast-forward만 하고 다시 ref를
  해석하지 마라. 갱신한 HEAD가 목표 SHA와 일치하는지 확인하라.
- 운영 스킬 §§0–1의 seed check, 잠긴 venv 동기화와 CLI/import 검증을 실행하라.
  같은 Runtime의 CLI로 운영 스킬 §4의 bindings check를 실행하라. 예전 설정으로
  검사할 수 없는 경우 설정을 임의로 우회하지 말고 아래 [6]의 승인된 변경 뒤에 검사하라.
  통과하지 않은 채 LaunchAgent를 적용하거나 Owner를 시작하지 마라.

[6. owner.json 및 pi — 변경할 키와 pi 설치/로그인 연결을 승인]
- 운영 스킬 §§2, 4를 따른다. 머신별 값과 기존 Temporal/Vault/State 바인딩을
  유지하라. obsolete settings.hermes와 C8의 이전 Discord/명령 키는 제거하라.
  C9의 hermestrace_* 키를 대응하는 lemnosisland_* 키로 바꾸되 socket과
  credential_file은 수신기가 없으므로 설정하지 마라(옛 값도 복사하지 않는다).
- pi 1.10.0이 없으면 Owner가 승인한 설치 방법으로 준비하고, settings.pi의 node와
  cli에는 절대 Node 실행 파일 및 실제 CLI 엔트리포인트를 지정하라. 관리용 셸
  래퍼를 지정하지 마라. 전용 pi agent 디렉터리에서 정확한 기존 Owner 로그인
  symlink와 offline auth check를 검증하라. 로그인이 필요하면 Owner가 직접 한다.
  실제 모델 호출로 확인하지 마라.

[7. Host Notify — Notify만 별도 승인, bot·route는 Owner가 직접 배치]
- host-provision의 Procedure §§1, 3, 5를 따라 Notify만 계획·설치(또는 승인된
  레시피 갱신)하라. 기존 설치 거부를 강제로 우회하지 마라. Owner가 독립
  KnowledgeOS bot 자격증명을 지정된 0600 파일에 두고, 비공개 bot·채널을
  확인한 뒤 운영 스킬 §2의 0600 route 파일을 직접 배치하게 하라. route의
  숫자 채널 ID, generation, 비밀이 아닌 bot_revision을 확인하라. 설정 승인을
  받아 C8.notify_route_file을 그 절대 경로로 연결하라.
- Host Notify offline status에 knowledgeos가 표시되는지 확인하라. 이는 파일
  형식/권한 검증이지 Discord 권한이나 실제 전달 검증이 아니다. 토큰을 읽거나
  출력하지 말고 시험 메시지나 스레드를 만들지 마라.

[8. LaunchAgent 및 기동 — 적용, 시작, 필요 시 운용 재개를 각각 승인]
- 운영 스킬 §5의 dry-run에서 확인한 config/label/plist와 새 interpreter를
  대조하여 보여주고, 승인 후 적용하라. 등록 뒤에는 로드만 되고 중지 상태임을
  확인하라. plist를 직접 고치지 마라.
- 시작 전에 State의 기존 unknown 기준(식별자/건수)과 다음 예약 밤의 관찰
  일정을 기록하라. 어떤 인입과 스케줄을 언제 재개할지 Owner에게 승인받아라.
  승인된 스케줄 설정만 복원하고, 기동 자체도 별도 승인받아 운영 스킬 §6으로
  실행하라. 기동에는 Temporal/Docker 자동 기동, 놓친 잡 실행, 복구, Vault
  쓰기 및 실제 알림이 따를 수 있음을 먼저 알려라. 원래 중지 상태였더라도
  이번 시작이 명시적으로 승인된 경우에만 기동하라.
- 운영 스킬 §§6–7에 따라 health의 healthy/blockers/dependencies를 확인한 뒤,
  승인된 정상 예약 실행으로 한 밤을 관찰하라. Work 완료, 실제 notice 결과
  (Owner가 비공개 수신처에서 확인한 경우에만 전달 확인), 기준 이후 새 unknown
  건수를 시간 범위와 함께 기록하라. 밤을 아직 관찰하지 않았으면 not_run이다.
  수동 잡, 재발송, 별도 모델/Obsidian/Discord smoke로 대신하지 마라.

[중단과 보고]
- 권한 없음, 배수 근거 없음, 백업·보존 실패, 실행 실패나 예상과 다른 결과가
  있으면 뒤 단계를 진행하지 마라. 확인된 실패와 결과 불명을 구분하라. 원본
  receipt/로그와 서비스 상태를 먼저 확인하고 부작용 있는 명령을 맹목적으로
  재시도하지 마라. 새 State 기록 뒤 소스만 자동 rollback하지 마라. push, PR,
  reset, 미승인 State 변경 및 Obsidian 설정/플러그인 변경은 금지한다.
- 이전/목표/실제 전체 SHA와 버전, 배수 관측과 C2 처분, 백업·동결·L0 보존 및
  퇴역 결과, 변경한 설정 키와 승인된 서비스 상태를 보고하라. 명령과 실제
  결과를 배포/런타임/외부 서비스로 나누고 health blockers, 예약 밤 notice와
  새 unknown 건수, 미실행 검증과 중단 지점을 적어라. 자격증명이나 비공개
  기록 내용은 포함하지 마라.
```

## 운영 근거

- [KnowledgeOS Owner 운영 절차](../skills/knowledgeos-owner/SKILL.md) · [KnowledgeOS 경계와 권한](../../AGENTS.md)
- [LemnosIsland L0 보존 규칙](../../../LemnosIsland/AGENTS.md#preference-layer) · [Host Notify와 Hermes 퇴역 절차](../../../../Host/.agents/skills/host-provision/SKILL.md)
