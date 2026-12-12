# KnowledgeOS Owner 업데이트 실행 프롬프트

이미 Owner가 설치된 **macOS 로컬 실행 머신**에서 사용하는 agent용 프롬프트다. 개발 서버에서 실행하거나, 최초 설치·State 마이그레이션을 대신하는 용도가 아니다.
이전 Hermes 바인딩에서 Work 3으로 옮기는 운영 Mac은 [일회성 전환 프롬프트](owner-cutover-work3.md)를 사용한다.

## 재사용 방법

로컬 AgentFabric 저장소를 agent의 작업 디렉터리로 열고 다음처럼 요청한다.

> `Operations/KnowledgeOS/.agents/prompts/owner-update.md`를 읽고, 그 안의 실행 프롬프트에 따라 이 머신의 KnowledgeOS Owner를 업데이트해줘. 배포 대상은 `origin/main`이야.

`origin/main`이 아닌 리비전을 배포하려면 요청에서 승인된 remote ref 또는 commit SHA를 명시한다. 아래 프롬프트의 기본값보다 사용자가 이번 요청에 명시한 값이 우선한다. 이 파일은 사전 승인서가 아니다. **단순 열람·검토·저장 요청은 배포 권한을 부여하지 않으며, 사용자가 업데이트 실행을 명시적으로 요청한 경우에만 아래 권한을 적용한다.**

## 실행 프롬프트

```text
이 머신의 KnowledgeOS Owner를 아래 범위로 업데이트하라.
계획 설명에서 멈추지 말고, 안전 조건을 충족하면 실행과 검증까지 완료하라.

[배포 대상]
- 저장소: 현재 AgentFabric 체크아웃
- 승인된 배포 리비전: origin/main
- Owner 설정: Runtimes/knowledgeos-runtime/owner.json
- Runtime: Runtimes/knowledgeos-runtime/
- LaunchAgent: com.agentfabric.knowledgeos.owner
- 사용자가 이번 실행 요청에서 명시한 값이 위 기본값보다 우선한다.
- 기존 서비스가 다른 config/label을 사용한다면 임의로 대체하지 말고
  실제 등록 정보를 확인하여 불일치를 보고하라.
- macOS의 기존 Owner 업데이트만 대상으로 한다. 다른 OS나 최초 설치라면
  변경 전에 중단하고 적용할 수 없는 조건을 설명하라.

[실행 권한]
다음을 이번 업데이트 실행 요청으로 승인한다.
- 승인된 remote fetch 및 현재 배포 브랜치의 fast-forward 갱신
  (현재 브랜치가 main이면 로컬 main의 fast-forward도 포함)
- Owner 정상 중지
- 로컬 비공개 복구 백업 생성
- 잠금 파일 기준 Runtime 의존성 동기화
- 이번 변경에 필요한 pi 로그인 연결 및 LaunchAgent 갱신
- 기존에 실행 중이었던 Owner의 재시작
- health 및 읽기 전용 검증

승인하지 않는 작업:
- push, PR 생성, 개발 브랜치 통합, 강제 reset, stash, 변경 삭제
- 자격증명 변경·출력·외부 전송
- Vault 내용 변경이나 작업의 수동 실행
- Obsidian 설정·플러그인 변경
- Host Temporal/Docker 업그레이드 또는 명시적인 중지
- 근거 없는 State 마이그레이션이나 설정 추측

기존 Owner를 재시작할 때 서비스의 정상 시작 동작에 따른
Temporal/Docker 기동, 스케줄 복구, Vault 쓰기와 알림은 허용한다.
원래 중지 상태였다면 업데이트 후에도 중지 상태를 유지하라.
실행 상태가 불명확하면 중지 상태로 간주하지 말고 먼저 확인하라.

[사전 확인]
1. 저장소 및 KnowledgeOS의 AGENTS.md와 다음 운영 절차를 읽어라.
   Operations/KnowledgeOS/.agents/skills/knowledgeos-owner/SKILL.md
   이 작업은 로컬 배포이며 소스 개발·dev 통합·push·PR 작업이 아니다.
2. 실제 배포 체크아웃인지 확인하라.
   task worktree, dirty checkout, 배포 브랜치와 승인된 대상의 불일치,
   divergent history이면 변경을 보존하고 중단하라.
   배포를 위해 다른 브랜치로 전환하지 마라.
3. 민감정보를 출력하지 않고 실제 config, Runtime, State, Vault 경로와
   LaunchAgent 등록 정보, Owner 실행 상태를 확인하라.
4. fetch 후 이전 HEAD와 목표 commit SHA를 기록하고 변경 내용을 검토하라.
   KnowledgeOS뿐 아니라 OperationKit과 관련 Host 변경도 확인하라.
   이후 검토·적용은 이 SHA를 기준으로 하여 도중에 움직인 remote ref를
   재해석하거나 검토하지 않은 리비전을 배포하지 마라.
5. 런타임 바인딩 또는 이력 형식이 바뀐다면 운영 스킬 §1의 배수 조건을
   확인하라. 이전 Work/Action 이력, 진행 중인 요청의 상태와 대기 중인
   미리보기를 확인할 수 없거나 처리 결정이 없다면 배포하지 마라.
6. 호환성을 깨는 설정 변경이나 별도 State/Core live migration이
   필요한지 확인하라. 명시된 안전한 절차가 없거나 이번 권한을
   넘는다면 실제 배포 전에 중단하고 필요한 결정을 설명하라.

[업데이트]
1. 원래 실행 중이었다면 Owner를 정상 중지하고 실제 종료를 확인하라.
   Temporal/Docker는 그대로 두어라.
2. State와 Runtime을 저장소 추적 대상 및 Vault 밖의 로컬 비공개
   위치에 복구 가능하게 백업하라. 접근 권한을 제한하고 백업 결과를
   확인하라. 자격증명 내용을 로그나 응답에 노출하지 마라.
   백업에 실패하면 소스나 Runtime을 갱신하지 마라.
3. 현재 배포 브랜치를 검토한 목표 commit SHA로 fast-forward만 하라.
   editable 설치이므로 실행 중인 Owner 아래에서 소스를 바꾸지 마라.
4. 저장소 루트를 절대 경로 R로, 확인한 설정 경로를 CFG로 두고
   다음을 실행하라. 각 명령이 실패하면 후속 단계로 진행하지 마라.

   python3 Core/tools/seed.py check KnowledgeOS

   UV_PROJECT_ENVIRONMENT="$R/Runtimes/knowledgeos-runtime/.venv" \
     uv sync --project "$R/Operations/KnowledgeOS" --frozen --no-dev

   KOS="$R/Runtimes/knowledgeos-runtime/.venv/bin/knowledgeos"
   "$KOS" --help
   "$KOS" bindings check --config "$CFG"

   위 경로는 기본 Runtime 기준이다. 사용자가 다른 Runtime을 명시하고
   기존 등록과 일치함을 확인했다면 그 경로를 일관되게 사용하라.
   실행 명령의 tool pin은 현재 저장소 운영 절차를 따라라.
5. owner.json은 기존 머신별 값을 유지하라.
   이번 변경에서 필수로 요구하고 값의 근거가 명확한 항목만 수정하라.
   개발 서버의 설정이나 예제 설정으로 덮어쓰지 마라.
   판단할 수 없는 필수 값이 있으면 중단하라.
6. 모델 런타임 구성이 바뀌었다면 knowledgeos-owner 스킬 §4에 따라 pi 버전과
   로그인 링크를 확인하라. 자격증명을 복사하거나 기존 프로필을 삭제하지 마라.
   실패나 누락된 자격증명은 숨기거나 임의로 보충하지 마라.
7. 서비스 생성 코드·실행 환경·경로가 바뀌었다면
   install service --config "$CFG" --dry-run 결과를 검토한 후 적용하라.
   위 install 명령은 "$KOS"의 하위 명령이다.
   사용자가 승인한 custom label/plist가 있다면 그대로 유지하라.
   이 명령은 서비스를 등록하지만 시작하지 않는다는 점에 유의하라.

[검증과 실패 처리]
- 원래 실행 중이었다면 Owner를 시작하고
  "$KOS" health --config "$CFG"로 healthy 여부와 blockers/dependencies를
  확인하라. Docker/Temporal 콜드 스타트는 운영 절차의 대기 범위를 적용하라.
- 원래 중지 상태였다면 시작하지 말고 설치·설정 검증만 수행하라.
  런타임 health는 미실행으로 보고하라.
- 실패하면 후속 단계로 진행하거나 성공으로 보고하지 마라.
  실패 결과를 확인하기 위해 부작용 있는 명령을 무작정 반복하지 마라.
  특히 새 State가 기록된 뒤 소스만 자동으로 되돌리지 마라.
  실패 단계, 현재 실행 상태, 백업 위치, 안전한 복구 선택지를 보고하라.
- 마지막으로 이전/이후 리비전, 백업 위치, 변경한 설정 키,
  pi 로그인 링크·서비스 적용 여부, 실제 실행한 검증과 결과,
  Owner 및 Temporal의 최종 상태를 간결하게 보고하라.
  배포·런타임·외부 서비스 관측과 미실행 항목을 구분하라.
```

## 운영 근거

- [KnowledgeOS Owner 운영 절차](../skills/knowledgeos-owner/SKILL.md)
- [KnowledgeOS 경계와 권한](../../AGENTS.md)

이 파일은 운영 절차를 실행 요청에 묶어 재사용하기 위한 프롬프트다. 실제 설치·설정·서비스 동작은 현재 저장소의 운영 절차와 구현을 확인하며, 백업이나 health 검증을 완료한 사실을 대신하지 않는다.
