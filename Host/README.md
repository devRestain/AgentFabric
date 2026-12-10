# Host 프로비저닝

`Host/`는 저장소 최상위에 놓이는 호스트 인프라 프로비저닝 디렉터리로, `Core/` 시드 및 Core 릴리스 매니페스트와 분리되어 있습니다. Core를 읽거나 채택하는 데 이 디렉터리의 도구를 실행할 필요는 없습니다.

`Host/provision.sh`(또는 `python3 Host/provision.py`)는 공유 Temporal 인프라, 범위가 제한된 Hermes 런타임, 그리고 Operation별 아웃바운드 Discord 알림 전송(`notify`)을 선택적으로 설치합니다. 기존 설치를 자동 채택하거나, 계정 설정이나 봇 토큰을 생성·복사하거나, Operation 네임스페이스/클라이언트/Worker를 생성하거나, UI를 설치하거나, 자동 시작을 등록하지 않습니다.

## 사전 요구사항

- 공통: 사전 설치된 Python 3.11+, POSIX 셸
- Notify: 추가 사전 요구사항 없음(표준 라이브러리만 사용, 설치 시 네트워크 호출 없음)
- Hermes: `git`, `tar` 및 압축 해제 유틸리티
- Temporal: Docker, Docker Compose, 접근 가능한 Linux 데몬
- 네트워크 접근과 충분한 디스크 공간은 Temporal/Hermes 실제 설치 시에만 필요하며, `--plan`, `--prepare`, `--component notify` 설치 단계에서는 필요하지 않습니다.

이 도구는 호스트 사전 요구사항, 전역 Python/npm 패키지, 셸 시작 파일, 전역 런처, 전역 `PATH` 항목을 설치하지 않습니다.

- **Hermes 플랫폼 지원**: 네이티브 macOS 및 **glibc Linux** (ARM64/x86_64). Linux 호스트에는 `libatomic.so.1`, `libstdc++.so.6`, `libgcc_s.so.1`이 미리 설치되어 있어야 하며, 누락 시 upstream PM이 시스템 패키지 설치를 시도하기 전에 사전 점검에서 거부합니다. musl Linux와 네이티브 Windows는 지원하지 않습니다.
- **시스템 패키지 설치 차단**: Hermes 하위 프로세스에는 호스트 패키지 관리자(`sudo`, `apt-get`, `dnf`, `yum`, `zypper`, `pacman`, `apk`, `brew`)보다 우선하는 런타임 로컬 거부 래퍼가 배치되어 예기치 않은 시스템 패키지 설치를 막습니다. 이는 범위가 제한된 하위 프로세스 환경에만 적용되며 계정 `PATH`는 건드리지 않습니다.
- **Temporal 아키텍처**: 각 이미지는 멀티 플랫폼 index 다이제스트로 고정되어 있고, `service.py`가 Docker 데몬 아키텍처(`docker info`)를 읽어 `linux/arm64` 또는 `linux/amd64` manifest를 선택합니다. 그 밖의 플랫폼은 거부합니다. 두 플랫폼의 이미지는 같은 버전이지만 서로 다른 빌드이며, PostgreSQL 데이터 디렉터리(`States/System/Temporal/postgres`)는 처음 만든 아키텍처에서만 사용합니다(아키텍처가 다른 호스트로 복사하지 않습니다).

## 계획, 준비, 설치

저장소 루트는 `Host/provision.py`의 위치에서 자동으로 파생됩니다(`--root` 옵션 없음). 저장소 루트는 심볼릭 링크 조상과 제어 문자가 없는 정규 절대 경로여야 하며, 공백과 유니코드 경로를 지원합니다. `--component`로 `temporal`, `hermes`, `notify`, 또는 기본값 `all`을 선택할 수 있습니다.

```sh
sh Host/provision.sh --plan
sh Host/provision.sh --prepare
# --prepare는 다운로드, 데몬 접근, 설치, 빌드, 서비스 시작을 수행하지 않습니다.
sh Host/provision.sh --component temporal
sh Host/provision.sh --component hermes
sh Host/provision.sh --component notify
```

설치 단계는 Temporal 이미지를 pull하고 Hermes를 설치/빌드하며 Notify 레시피와 빈 `bots/` 디렉터리를 배치할 뿐 **어떤 서비스도 시작하지 않습니다.** 이후 아래 명령을 명시적으로 실행합니다.

```sh
python3 Runtimes/Temporal-runtime/service.py start
# 다른 로컬 스택과 포트가 겹치면 start --port 17233 (허용 범위 1–65535)
python3 Runtimes/Temporal-runtime/service.py status
python3 Runtimes/Temporal-runtime/service.py stop
python3 Runtimes/Temporal-runtime/service.py sync-clock   # macOS: Docker VM 시계를 호스트에 맞춤
Runtimes/Hermes-runtime/bin/hermes --version
python3 -B Runtimes/Notify-runtime/notify.py status
```

Temporal은 호스트에서 실행되는 Operation 클라이언트(예: Hermes를 호출하는 KnowledgeOS Owner)가 접속할 수 있도록 **frontend 하나만 `127.0.0.1:7233`에 공개**합니다. `start --port <포트>`로 루프백 포트를 지정할 수 있으며 기본값은 7233, 허용 범위는 1–65535입니다. 바인딩은 컨트롤러가 직접 설정하며 주변 `AF_TEMPORAL_*` 환경 변수로 바꿀 수 없습니다. PostgreSQL과 스키마 도구는 internal `private` 네트워크만 사용하고, Server만 포트 공개용 non-internal `published` 네트워크에 추가로 참여합니다. 다른 포트나 Web UI는 공개하지 않습니다.

frontend에는 인증이 없으므로 **같은 호스트의 프로세스가 접근할 수 있는 루프백 서비스**로 취급해야 합니다. 외부 인터페이스로의 바인딩이나 프록시 노출은 이 레시피의 범위가 아닙니다. `status`는 현재 저장소 루트의 Compose 프로젝트·private 네트워크 이름과 실행 중인 Server의 **실제 공개 바인딩**을 출력합니다(중지 상태이면 기본 시작 주소만 안내). 컨테이너 클라이언트는 해당 private 네트워크에서 `server:7233`을 사용합니다. 네임스페이스는 자동 생성하지 않으며 각 Operation 소유자가 생성·관리합니다. 워커 큐, SDK 클라이언트, Web UI, 도메인 마운트는 포함되지 않습니다.

- `start`는 PostgreSQL 준비를 기다린 뒤 없는 공유 데이터베이스만 생성하고, 실제 `schema_version` 테이블을 검사해 미적용 스키마를 적용한 다음 Server 헬스를 기다립니다. `start`를 반복 실행해도 기존 데이터베이스는 보존됩니다.
- `stop`은 현재 저장소 루트의 컨테이너와 네트워크만 제거하며 private 데이터베이스 파일은 그대로 유지합니다.
- `sync-clock`은 macOS에서만 동작합니다. macOS의 Docker는 항상 VM 안에서 돌고, 이 VM은 호스트가 잠들면 함께 멈췄다가 깨어난 뒤 최대 30여 분 늦은 시계로 다시 움직입니다. 이 상태에서 Temporal이 시각을 기록하면 VM의 NTP가 나중에 시계를 한 번에 당길 때 Activity timeout이 실제 실행 시간과 무관하게 발동합니다. `sync-clock`은 실행 중인 PostgreSQL 컨테이너로 VM 시계를 세 번 읽고, 0.5초 넘게 차이 나면 고정된 PostgreSQL 이미지로 만든 일회용 컨테이너(`CAP_SYS_TIME`만 부여, 네트워크 없음, pull 없음)에서 VM 시계를 호스트 시각으로 맞춘 뒤 다시 확인합니다. 다른 플랫폼에서는 Docker가 호스트 커널 시계를 그대로 쓰므로 아무것도 바꾸지 않습니다. KnowledgeOS Owner는 호스트가 잠들었다 깨어난 뒤 첫 Work를 시작하기 전에 이 명령을 호출합니다.
- 컨테이너에는 재시작 정책을 두지 않습니다. 프로비저닝도 자동 시작을 등록하지 않습니다. 소유자가 선택한 Linux 부팅 자동 기동은 아래 사용자 systemd 서비스로만 별도 등록합니다.

## Linux 부팅 자동 기동 — 선택 사항

`temporal/agentfabric-temporal.service.in`은 기존 컨트롤러로 PostgreSQL과 Temporal을 함께 시작하는 **사용자 systemd** 서비스 템플릿입니다. 명시적으로 등록한 경우에만 동작하며, Operation 워커나 Hermes는 시작하지 않습니다. 등록·해제 절차는 `Host/.agents/skills/host-provision/SKILL.md`의 systemd 절을 따릅니다.

- `Linger=yes`인 계정에서는 로그인 없이 사용자 서비스가 시작됩니다. Docker가 아직 준비되지 않았으면 15초 간격으로 기동을 재시도합니다.
- PostgreSQL 준비, 기존 스키마 확인·미적용 마이그레이션, Temporal 준비 확인이 끝나면 `active (exited)`가 됩니다. 이는 컨트롤러가 성공했다는 뜻이며, 컨테이너 상태 감시는 아닙니다. 이후 Docker/컨테이너 장애 시에는 상태를 확인한 뒤 서비스를 명시적으로 재시작합니다.
- 서비스가 관리하는 동안에는 `systemctl --user start|stop|restart agentfabric-temporal.service`를 사용합니다. `stop`은 해당 스택의 컨테이너·네트워크를 제거하지만 DB 데이터는 유지합니다.
- WSL에서는 **배포판 기동 시** 자동 시작됩니다. Windows 재부팅만으로 배포판이 자동 실행된다고 보장하지 않으며, Windows 측 자동 실행은 별도 설정·검증 대상입니다.

현재 PostgreSQL은 **Temporal 전용 저장소**입니다. AgentFabric 사용 경험을 개선하는 후속 Operation이 DB를 필요로 하더라도 Temporal의 superuser 자격증명이나 내부 테이블을 재사용하지 않습니다. 해당 Operation의 DB·role·접근 권한·백업 범위를 별도로 설계·승인하고, 애플리케이션용 PostgreSQL 서비스도 분리하는 것을 기본 방향으로 삼습니다. 워크플로 관측은 Temporal API를 사용합니다. 이 자동 기동 설정은 새 DB·계정·포트를 만들지 않습니다.

## 설치 소유권 및 핀

프로비저너는 재구성 가능한 런타임 자산을 `Runtimes/Temporal-runtime/`, `Runtimes/Hermes-runtime/`, `Runtimes/Notify-runtime/`에, 영구 호스트 서브시스템 상태를 `States/System/Temporal/`, `States/System/Hermes/`, `States/System/Notify/`에 배치합니다. Operation 소스/State나 `Vaults/`는 변경하지 않습니다.

- **Temporal 상태와 권한**: PostgreSQL 데이터와 새로 생성된 private 자격증명(`credentials.json`, mode `0600`, 출력 금지)이 `States/System/Temporal/`에 함께 저장됩니다. 런타임 자산 디렉터리를 삭제해도 이 영구 상태는 삭제되거나 이동되지 않습니다.
- **Notify 자격증명과 전송 규약**: 프로비저닝은 mode `0700`인 `States/System/Notify/bots/` 디렉터리만 만들며 토큰 파일은 절대 생성하지 않습니다. 소유자가 Operation별 봇 토큰을 `States/System/Notify/bots/<operation_id>.json`(mode `0600`, `{"token": "<bot token>"}`)에 직접 배치합니다. `notify.py status`는 오프라인으로 권한과 형식이 올바른 토큰 파일을 가진 Operation 목록만 출력하며 토큰은 절대 출력하지 않습니다. `notify.py send --operation <id> --channel <channel_id> [--idempotency-key <key>]`는 stdin의 UTF-8 텍스트(1–2000자)를 Discord REST API v10(`POST https://discord.com/api/v10/channels/<channel_id>/messages`, 스레드 ID도 채널 ID로 사용, `allowed_mentions: {"parse": []}`, 키가 있으면 25자 이하 결정적 `nonce`와 `enforce_nonce: true`)으로 단일 시도 전송하고 자동 재시도하지 않습니다. stdout에 JSON 영수증 한 줄(`success`, `error`, `status`, `message_id`, `retry_after`)을 출력하며 종료 코드는 `0`(전달 완료), `1`(명백한 미전달: HTTP 4xx·429, 잘못된 입력, 토큰 누락/오류), `3`(결과 불명: 타임아웃·연결 끊김·5xx·파싱 불가 응답), `2`(인자/소유권/권한 거부, stderr 출력)입니다. 채널 라우팅, 영구 의도, 불명 결과 정리는 각 소유 Operation의 책임입니다.
- **Notify 스레드 생성**: `notify.py thread --operation <id> --channel <channel_id> --message <message_id> --name <스레드 이름> [--auto-archive 60|1440|4320|10080]`는 기존 메시지에서 공개 스레드를 만듭니다(`POST https://discord.com/api/v10/channels/<channel_id>/messages/<message_id>/threads`, `{"name": ..., "auto_archive_duration": ...}`, 보관 시간(분) 기본값 10080). 봇에는 **"Create Public Threads"**와 **"Send Messages in Threads"** 권한이 필요하며, 아래의 확인 조회에는 "View Channel"과 "Read Message History"도 필요합니다. 스레드 이름은 공백만이 아니어야 하고 100자 이하이며 제어 문자를 포함할 수 없고, 요청 전에 검증합니다. 메시지 하나에는 스레드가 하나만 있을 수 있어, Discord가 HTTP 400과 오류 `code` 160004로 응답하면 메시지를 **한 번만** 조회해 `thread.id`가 있으면 기존 스레드로 보고합니다(`existing: true`). POST는 다시 보내지 않으며 자동 재시도도 없습니다. stdout에 JSON 영수증 한 줄(`success`, `error`, `status`(결과를 결정한 응답의 HTTP 상태), `thread_id`, `existing`, `retry_after`)을 출력하며 종료 코드는 `0`(생성 또는 기존 스레드 확인), `1`(명백한 미생성: 그 밖의 HTTP 4xx·429, 토큰 누락/오류), `3`(결과 불명: 타임아웃·연결 끊김·5xx·파싱 불가 응답, 160004 이후 조회 실패 또는 `thread.id` 없음), `2`(인자/소유권/권한 거부, stderr 출력)입니다.
- **컨테이너 바인드 마운트 권한**: 비비밀 입력 파일인 `setup-postgres.sh`와 `dynamicconfig.yaml`은 컨테이너 비루트 사용자(UID 1000)가 읽을 수 있도록 mode `0644`로 생성됩니다. 자격증명과 소유권 마커(`.host-provision.json`)는 private 디렉터리 내부에서 mode `0600`으로 유지됩니다.
- **Temporal 핀**: `Host/temporal/compose.yaml`이 핀 기준이며, PostgreSQL 16.14와 Temporal Server/admin-tools 1.31.3을 멀티 플랫폼 index 다이제스트로 고정하고, 플랫폼은 Docker 데몬 아키텍처에 따라 `linux/arm64`·`linux/amd64` 중 하나로 정합니다.
- **Hermes 핀**: 공식 `NousResearch/hermes-agent` 저장소의 커밋 `bf0203a794a07aac3ff764972ab9087baa4e4f4e`(v0.22.5)을 설치합니다. 도구와 의존성 버전은 upstream 저장소의 `pm/lock.json`, `pm/uv.lock`, 루트 `uv.lock`, npm 락파일이 제어합니다. upstream PM은 기본 `all` extras로 런타임/애플리케이션 세대를 생성하며 `agent-browser`와 `cua-driver`는 제외합니다. 소스 완료 단계는 CLI/TUI/Web 산출물을 빌드하고 Desktop은 제외합니다.
- **Hermes 격리**: Hermes는 `cli.expose_on_path: false` 설정으로 `States/System/Hermes/`에 새 영구 홈을 갖습니다(프로필, 세션, 설정, 하위 프로세스 `private-home/`, upstream PM의 `installs/`). 재구성 가능한 도구, 캐시, 소스/산출물은 `Runtimes/Hermes-runtime/` 아래에 유지되며, 래퍼는 `HERMES_RUNTIME_DIR`을 해당 런타임의 `tools/`에 명시적으로 바인딩하고 공급자 자격증명이나 사용자 Python/uv/npm/Git 설정을 상속하지 않습니다.
- **사전 점검 및 멱등성**: 쓰기 전에 모든 대상 경로를 검사합니다. 비어 있지 않은 미소유 디렉터리, 심볼릭 링크 조상/리프, 변경된 관리 자산, 다른 루트의 소유권 마커, 변경된 레시피는 덮어쓰지 않고 거부합니다. 이미 완료된 동일 설치를 다시 실행하면 재설치, 자격증명 회전, 이미지 pull, 서비스 재시작을 수행하지 않습니다. 중단된 동일 소유 설치는 데이터 삭제 없이 Git/upstream PM 및 PostgreSQL 스키마 상태를 통해 재개됩니다. 원래 자격증명 파일이 없는 데이터베이스는 거부됩니다. 같은 루트에 대해 프로비저닝이나 `start`를 동시에 실행하지 말고, 충돌하거나 변경된 설치는 소유권 마커를 지우지 말고 명시적으로 중지·조정해야 합니다.

## 오프라인 검증 및 일회용 실습 정리

네트워크나 Docker 없이 오프라인으로 `--plan`, `--prepare`, `notify` 동작을 확인하려면 아래 단위 테스트를 실행합니다.

```sh
make -C Host test
```

실제 설치와 서비스 기동을 검증할 때는 라이브 체크아웃 대신 `Tmp/worktrees/<slug>/` 워크트리나 별도의 일회용 클론에서 실행하십시오. Temporal Compose 프로젝트 이름은 정규 저장소 루트의 해시에서 파생되므로 체크아웃마다 격리됩니다. Hermes 확인 시에는 공급자 인증, 게이트웨이 시작, 예약 작업, 모델 호출 없이 `--version`만 실행하고, Notify 확인 시에는 오프라인 `status`만 실행합니다.

일회용 체크아웃의 일반 정리는 `stop`으로 충분합니다. 일회용 설치 데이터를 모두 제거하려면 정확한 체크아웃 경로를 먼저 확인하고 필요한 증거를 보존한 뒤 실행합니다.

```sh
python3 Runtimes/Temporal-runtime/service.py stop
# 주의: 아래 명령은 일회용 체크아웃에서만 실행하십시오. 라이브 호스트 상태를 삭제하지 마십시오.
rm -rf -- Runtimes/Temporal-runtime Runtimes/Hermes-runtime Runtimes/Notify-runtime \
  States/System/Temporal States/System/Hermes States/System/Notify
```

전역 Docker prune, 볼륨 삭제, 자격증명 복사, 기존 서비스 재시작은 호스트 프로비저닝 범위에 포함되지 않습니다.
