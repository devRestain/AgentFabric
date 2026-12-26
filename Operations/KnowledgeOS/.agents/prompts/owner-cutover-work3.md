# KnowledgeOS Work 3 일회성 Mac 전환 실행 프롬프트

이전 바인딩이 설치된 **실제 운영 Mac**에서 Owner와 함께 한 번만 실행한다. 일반 업데이트, 최초 설치, 개발 서버 검증용이 아니다. 대상은 **Core 1.6.0 / work 3.1.0 / pi 1.10.0**이다. 이 파일을 읽거나 저장하는 것만으로는 어떤 변경도 승인되지 않는다.

## 사용 방법

Owner가 Mac의 실제 배포 체크아웃에서 승인할 remote/ref를 `git fetch <remote> <ref>`로 먼저 받아 둔다. `git rev-parse --verify 'FETCH_HEAD^{commit}'`으로 전체 SHA를 확인하고, checkout을 갱신하지 않은 채 `git show <SHA>:Operations/KnowledgeOS/.agents/prompts/owner-cutover-work3.md`로 이 프롬프트를 읽는다. 같은 체크아웃에서 agent를 열고 요청한다.

> `git show <SHA>:Operations/KnowledgeOS/.agents/prompts/owner-cutover-work3.md`를 읽고 이 Mac의 KnowledgeOS 전환을 진행해줘. 방금 fetch한 `<remote>/<ref>`의 승인된 전체 commit SHA는 `<SHA>`야. 각 단계에서 바뀔 항목을 보여주고 내 승인을 받아줘.

## 실행 프롬프트

```text
현재 운영 Mac에서 아래 순서로 전환하라. 각 단계에서 읽기 전용 확인 결과와
변경 대상·효과를 먼저 보여주고, 표시된 변경을 Owner가 명시적으로 승인한
뒤에만 실행하라. 앞 단계의 승인, 일반 업데이트 승인, 로컬 배포 자체에 대한
승인으로 별도 작업까지 진행하지 마라. 확인 근거 또는 승인이 없으면 중단하라.
저장소와 KnowledgeOS의 AGENTS.md 및 아래 운영 근거를 [1]의 방식으로 읽어라.
이전 쪽의 조작은 이전 리비전의 절차를, 새 쪽의 조작은 승인 SHA의 절차를 따른다.

[1. 대상과 현재 상태 확인 — fetch는 별도 승인]
- macOS의 기존 서비스인지, 현재 checkout이 clean인 실제 배포 checkout인지
  확인하라. task worktree, dirty checkout, 승인 대상과 다른 배포 브랜치,
  divergent history면 그대로 두고 중단하라. 브랜치를 바꾸지 마라.
- 실제 LaunchAgent label/plist, Owner/Temporal 실행 상태, 절대 경로 R/CFG,
  Runtime/State/Vault 및 pi agent 디렉터리를 확인하라. plist·설정 전체나 토큰,
  환경변수 속 비밀 등 민감한 값을 출력하지 마라. 경로가 겹치거나 등록과 설정이
  다르면 추측하지 마라. 이전 Temporal address/namespace/queue와 런타임 바인딩,
  인입 경로 및 스케줄 설정·잡별 일시정지 상태를 구분해 기록하라.
- Owner가 fetch한 전체 SHA를 확인하라. 추가 fetch가 필요하면 승인된 remote/ref만
  별도 승인 후 fetch하라. 이전 HEAD와 목표 전체 SHA를 고정하고 fast-forward 가능
  여부와 승인 SHA의 Core manifest/work 버전, KnowledgeOS, OperationKit 및 관련
  Host 변경을 검토하라. 이후 움직인 ref가 아니라 그 SHA만 사용하라. 버전이나 필요한
  절차가 다르면 다시 승인을 받기 전 진행하지 마라.
- [5]에서 fast-forward하기 전까지 새 쪽 문서는 모두 `git show <SHA>:<path>`로
  읽어라. <path>는 저장소 루트 기준 경로다. 특히 배수·운영 절차는
  `Operations/KnowledgeOS/.agents/skills/knowledgeos-owner/SKILL.md` §1과 관련 절,
  Hermes 퇴역 절차는 `Host/.agents/skills/host-provision/SKILL.md`의 Retiring a
  previous Hermes install, L0 보존 규칙은 `Operations/LemnosIsland/AGENTS.md`의
  Preference layer를 승인 SHA에서 읽어라. checkout을 앞당겨 갱신하지 마라.

[2. 이전 바인딩 배수 및 C2 정리 — 인입/잡 중단, 의존성 기동, C2 처분, Owner 중지를 각각 승인]
- 새 인입(Thin Client/콘솔·자동화·InterOp 등)과 예약/수동 잡을 실제로 막고
  이전 상태와 복원 계획을 기록하라. 배수에 필요한 읽기 및 승인된 C2 처분만
  허용하라. 이 차단은 새 Owner의 health 확인 때까지 유지한다.
- 이전 Temporal에 연결 가능한지 읽기 전용으로 확인하라. 연결되지 않으면 Docker
  (`docker info`) 및 사용 중인 엔진(Colima라면 해당 프로필)의 상태도 확인하라.
  배수 조회에 필요한 의존성만 기동 범위와 효과를 설명하고 별도 승인받아라. 로컬
  Host Temporal이면 필요한 Docker/Colima를 먼저 기동하고 설치된 Host controller의
  service.py start를 이전 loopback 포트로 실행한다(host-provision §4). 조회만 하려고
  Owner를 시작하거나 Temporal을 설치·갱신하거나 새 namespace를 만들지 마라.
  승인이나 도구가 없거나 이전 Temporal에 접속·조회할 수 없으면 배수 미확인으로 중단하라.
- knowledgeos-owner §1의 배수 조건을 확인하라. OLD_ADDRESS, OLD_NAMESPACE,
  OLD_QUEUE를 실제 이전 바인딩 값으로 두고, 읽기 전용 Temporal CLI로 조회하라.

  temporal workflow list --address "$OLD_ADDRESS" --namespace "$OLD_NAMESPACE" \
    --query "ExecutionStatus = 'Running' AND TaskQueue = '$OLD_QUEUE'" --limit 0 --command-timeout 30s

  Work와 Action을 모두 포함해 잘리지 않은 전체 결과를 확인하라. State에서도
  admitted/running Work·요청, 처리 중인 Action과 해소되지 않은 in-flight dispatch가
  없는지 대조하라. 조회 실패·누락과 0건은 다르다. 서비스 중지 자체는 배수 증거가 아니다.
- 대기 중인 C2 preview는 별도로 열거하고 Owner가 항목별로 정한 적용 또는
  취소/종료를 이전 바인딩에서 처리하라. 멈춘 Owner가 처분에 꼭 필요하다면 인입·잡 등
  부작용을 억제할 방법을 확인한 뒤 이전 바인딩 기동을 별도로 승인받아라.
  적용으로 생기는 Vault 쓰기는 그 항목의 명시적 승인이 필요하다. 새 바인딩에서는
  이전 preview를 적용하거나 knowledgeos.work.v1 이력을 재생하지 마라. 이미 terminal인
  unknown과 보존된 응답은 증거로 남기고 효과를 다시 수행하지 마라.
- 모두 정리된 뒤 배수를 재확인하고, 아직 실행 중인 Owner만 운영 스킬 §6으로
  정상 종료하라. 종료와 추가 인입 없음이 확인되어야 다음으로 간다. Temporal과
  Docker는 이 작업에서 업그레이드하거나 중지하지 마라.

[3. 복구 백업 및 이전 Experience 동결 — 백업과 비공개 동결 복사를 각각 승인]
- checkout을 바꾸기 전에 운영 스킬 §0에 따라 State와 Runtime을 Git 추적 대상
  및 Vault 밖의 로컬 비공개 위치에 복구 가능하게 백업하라. 권한·백업 결과·복구
  범위를 확인하라. 로그인 링크를 따라가거나 자격증명 내용을 읽거나 복제하지
  마라. 별도 자격증명 복구가 필요하면 Owner에게 맡겨라. 백업이 확인되지 않으면
  큐, 소스, Runtime을 바꾸지 마라.
- C-D13: C9 큐(`<State>/experience`)에서 `experience_profile_version` 필드가
  없거나 비어 있는 이전 후보/큐 항목을 식별하라. 없으면 0건으로 기록한다. 있으면
  변경 없는 비공개 복사본과 digest를 남기고 대상·개수·digest를 검증하라. 이
  항목은 새 코드가 전달을 거부하므로 활성 큐에 그대로 둔다. State를 손으로 편집하거나
  항목을 옮기거나 삭제하지 마라. 버전 표기를 추가하거나 재전송하지 마라. 동결본은
  향후 형식에 맞게 재구성할 테스트 자료일 뿐이다. terminal unknown/응답은 보존한다.

[4. Hermes L0 보존 및 퇴역 준비 — 보존과 중지·비활성화/설치 archive를 각각 승인]
- 이전 KnowledgeOS Owner의 실제 Hermes 홈을 `settings.hermes.home` → 이전
  Owner 환경의 `$HERMES_HOME` → 그 사용자의 `~/.hermes` 순서로 해석해 절대 경로와
  근거를 기록하라. `$R/States/System/Hermes`가 있으면 그 경로와 실제 설치의 관계도
  확인해 기록하라. 홈이 공유되어 있으면 이전 KnowledgeOS 역할 프로필만 식별하라.
- 운영 스킬 §4와 LemnosIsland AGENTS.md의 Preference layer를 따른다. KnowledgeOS
  Hermes 역할 프로필 대화 기록을 변경 없는 confidential L0 복사본과 digest manifest로
  보존하라. Owner가 지정한 비공개 보관 위치와 관리 주체를 확인하라. 자격증명과 cache는
  제외한다. LemnosIsland 수신기로 보내거나 개인 세션으로 범위를 넓히지 마라. 퇴역 전
  한 건 이상 담긴 manifest와 digest를 검증하라. 기록이 실제로 0건인 경우에만 Owner의
  0건 확인을 기록해 대신할 수 있다. 경로·기록을 조사할 수 없거나 보존을 확인하지 못하면
  퇴역하지 마라.
- 보존이 확인된 다음에만 host-provision의 Retiring a previous Hermes install에
  따라 실제 Mac Hermes 서비스만 중지·비활성화하고 상태를 확인하라. 설치를 비공개로
  archive하고 검증하되 자격증명과 cache는 복사하지 마라. [8]의 새 Owner health가
  통과하기 전에는 Hermes 홈·Runtime/launcher·역할 프로필을 삭제하지 마라.

[5. 소스와 Runtime 갱신 — fast-forward 및 venv 동기화 승인]
- Owner가 중지된 상태에서 이미 fetch하고 검토한 SHA로만 `git merge --ff-only <SHA>`를
  실행하라. ref를 다시 해석하지 마라. 갱신한 HEAD가 목표 SHA와 일치하는지 확인하라.
- 새 Runtime 위치는 `Runtimes/knowledgeos/`다. 기존 Runtime이
  `Runtimes/knowledgeos-runtime/`이면 이 단계에서 새 위치에 venv를 새로 만들고, 기존
  폴더는 옮기거나 지우지 마라. 새 위치에 예전 venv·owner.json·로그가 이미 있으면
  목록만 보여주고 멈춰 처리 방법을 승인받아라. `harness/pi/`는 그대로 둔다.
- 운영 스킬 §§0–1의 seed check, 잠긴 venv 동기화와 CLI/import 검증을 실행하라.
  같은 Runtime의 CLI로 운영 스킬 §4의 bindings check를 실행하라. 예전 설정으로
  검사할 수 없는 경우 설정을 임의로 우회하지 말고 아래 [6]의 승인된 변경 뒤에 검사하라.
  통과하지 않은 채 LaunchAgent를 적용하거나 Owner를 시작하지 마라.

[6. owner.json 및 pi — 변경할 키와 pi 설치/로그인 연결을 승인]
- Runtime 위치가 바뀌면 승인받은 owner.json을 새 위치에 0600으로 복사하고 `runtime`과
  옛 폴더를 가리키는 경로만 새 위치로 고쳐라. 원본은 복구용으로 남기고, 이후 단계의
  CFG는 새 파일이다.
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

[8. LaunchAgent, 제한 기동 및 health — 적용, 시작/실패 시 중지, 운용 재개를 각각 승인]
- 운영 스킬 §5의 dry-run에서 확인한 config/label/plist와 새 interpreter를
  대조하여 보여주고, 승인 후 적용하라. 등록 뒤에는 로드만 되고 중지 상태임을
  확인하라. plist를 직접 고치지 마라.
- 시작 전에 State의 기존 unknown 기준(식별자/건수)과 다음 예약 밤의 관찰 일정을
  기록하라. 인입과 수동 잡 차단 및 기존 잡별 pause를 유지하고, 승인된 설정으로
  `settings.C7.scheduler_enabled: false`를 확인해 자동 스케줄도 막은 채 시작하라.
  운영 스킬 §6을 따른다. 기동에는 Temporal/Docker 자동 기동, 기존 작업 복구,
  Vault 쓰기 및 실제 알림 가능성이 있음을 먼저 알려라. 원래 중지 상태였더라도
  이번 기동을 승인받은 경우에만 시작하며, health 실패 시 중지도 이때 따로 승인받아라.
- 운영 스킬 §§6–7의 기동 대기 범위 안에서 health의 healthy/blockers/dependencies를
  확인하라. healthy를 확인하지 못한 Owner가 실행 중이면 승인된 정상 중지로 종료를
  확인하라. 실행 상태, health blockers 및 중지 결과를 보고하고 인입·스케줄 복원이나
  Hermes 삭제를 진행하지 마라.
- healthy를 확인한 뒤에만 Owner가 승인한 인입과 스케줄을 복원하라. 배수를 위해
  새로 pause한 잡 중 승인된 것만 실행 중인 Owner의 콘솔에서 재개하고 기존 pause는
  유지하라. 스케줄러 활성화를 위해 C7 설정을 복원해야 하면 설정 변경과 정상 중지·
  재기동을 각각 승인받아라(설정은 시작 시 적용되며 놓친 슬롯이 실행될 수 있다).
  재기동에도 같은 health/실패 시 중지 조건을 적용하고, 확인 전까지 인입을 열지 마라.
  복원된 인입과 잡별 상태를 확인하라.

[9. Hermes 삭제 — 건강한 새 Owner 확인 뒤 정확한 삭제 범위 승인]
- [8]의 healthy와 [4]의 L0 manifest/digest 또는 Owner 확인 0건, 서비스 중지·비활성화,
  비공개 설치 archive 검증을 다시 확인하라. 하나라도 확인되지 않으면 삭제하지 마라.
  실제 설치와 일치하고 별도로 삭제 승인을 받은 Hermes 홈·Runtime/launcher 및 이전
  역할 프로필만 host-provision 퇴역 절차에 따라 정리하라. 공유 홈 전체, 다른 서비스나
  개인 Hermes 설정은 삭제하지 마라.
- 옛 `Runtimes/knowledgeos-runtime/`은 새 Owner가 healthy이고 LaunchAgent plist와
  owner.json이 이 폴더를 가리키지 않음을 확인한 뒤, 별도 승인을 받아서만 삭제하라.

[10. 정상 예약 실행 관찰]
- 승인된 정상 예약 실행으로 한 밤을 관찰하라. Work 완료, 실제 notice 결과(Owner가
  비공개 수신처에서 확인한 경우에만 전달 확인), 기준 이후 새 unknown 건수를 시간
  범위와 함께 기록하라. 밤을 아직 관찰하지 않았으면 not_run이다. 수동 잡, 재발송,
  별도 모델/Obsidian/Discord smoke로 대신하지 마라.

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
