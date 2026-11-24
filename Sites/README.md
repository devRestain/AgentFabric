# AgentFabric Sites

AgentFabric과 각 Operation을 설명하는 하나의 HTML 모노레포입니다. 실행 대시보드가 아니라, 비개발자도 **목적 → 처리 흐름 → 코드 근거**를 따라 읽는 기술 문서입니다.

- `/`: AgentFabric과 Operation 목록
- `/knowledgeos/`, `/hermestrace/`: 각 Operation 소개
- `/<operation_id>/wiki/`: 반드시 제공하는 기술 위키
- 사용 화면·실시간 상태·콘솔: 실제로 구현·연결한 경우에만 추가합니다. 현재 등록된 표면은 소개와 위키뿐입니다.

KnowledgeOS의 기존 19개 해설과 검색·목차·기능별 인수 연결을 유지합니다. HermesTrace는 현재 수신 코드의 접수·영수증·Inbox 재구성을 설명하며, 검토·승격·배포 백엔드가 있다고 주장하지 않습니다.

## 어디를 고치나요?

| 위치 | 역할 |
|---|---|
| `sites.json` | 등록된 Operation ID와 공통 허브 구성 |
| `<id>/site.json` | 소유자, 원본 소스 위치, 현재 표면, 선별 공개 파일 목록, 위키 목차 |
| `<id>/_source/*.md` | 해당 Operation이 책임지는 유일한 위키 설명 원고 |
| `<id>/wiki/` | 생성된 HTML·검색 색인·공통 문서 자산 |
| `<id>/source/` | 명시적으로 선별한 코드·명세의 이스케이프된 텍스트 사본 |
| `<id>/export-manifest.json` | 이 Operation이 실제 제공할 파일의 정확한 목록 |
| `export-manifest.json` | 허브 파일 목록과 읽을 Operation별 manifest의 명시적 등록 |
| `content/site.css` | 허브·소개 페이지의 공통 표현 |
| `build_sites.py`, `site_checks.py` | 생성·신선도·링크·공개 경계 검사 |

공통 Markdown 렌더러와 CSS·검색·탐색·SVG는 별도 재사용 구현인 `../OperationKit/src/operationkit/wiki*`에 있습니다. KnowledgeOS 인수·상태 문법은 `site.json`의 선택적 adapter로 켜며 다른 Operation에 강제하지 않습니다. 원고의 KnowledgeOS 상대 근거 링크는 소유 소스 트리 기준 `docs/wiki`를 기준으로 해석하지만, 실제 출력은 이 저장소 안의 선별 사본으로만 연결됩니다.

코드 근거는 실행 가능한 원본 파일이 아니라 `<pre><code>` 텍스트 뷰입니다. 문서 안의 추가 링크는 원문 텍스트이며 자동으로 다른 파일을 내보내지 않습니다. State·Vault·자격 증명·저장소 전체를 제공하지 않습니다. `PROJECT_STATE.md`는 명시적으로 선별한 개발 근거 문서이지 실제 Owner State 디렉터리가 아닙니다.

## 컨테이너에서 생성·검사

호스트에 프로젝트 의존성을 설치하지 않습니다. KnowledgeOS가 고정한 개발 이미지(Python 3.12.8, uv 0.8.14)를 재사용합니다. `AGENTFABRIC_ROOT`는 모든 Sites worktree에서 **명시적으로** 지정해야 하며 부모 디렉터리를 추측하지 않습니다. 선택한 OperationKit worktree는 `OPERATIONKIT_ROOT`로 지정할 수 있습니다.

```sh
# 이미지가 없을 때 소유 프로젝트의 정식 이미지 생성 경로 사용
make -C /path/to/AgentFabric/Operations/KnowledgeOS image-build

# 최초 생성, 공통 등록·허브·공통 자산 변경 시 전체 생성
make build AGENTFABRIC_ROOT=/path/to/AgentFabric
make check AGENTFABRIC_ROOT=/path/to/AgentFabric

# 일반적인 Operation 전용 변경: 다른 Operation·허브·공통 파일을 쓰지 않음
make build OPERATION=knowledgeos AGENTFABRIC_ROOT=/path/to/AgentFabric
make check OPERATION=knowledgeos AGENTFABRIC_ROOT=/path/to/AgentFabric
make test AGENTFABRIC_ROOT=/path/to/AgentFabric
```

KnowledgeOS 소스 저장소의 `make wiki`와 `make wiki-check`는 이 생성기의 `--operation knowledgeos` 호출입니다. `SITES_ROOT=/path/to/sites-worktree OPERATIONKIT_ROOT=/path/to/kit-worktree`로 독립 worktree를 선택할 수 있습니다. 예전 `Operations/KnowledgeOS/docs/wiki/*.html`이나 외부 설명 원고는 유지하지 않습니다.

원고는 평문 Markdown, `[[page]]`, `{{sources}}`, `{{map}}`을 사용합니다. KnowledgeOS는 선택한 adapter를 통해 `{{acceptance:C1}}`, `{{state:evidence}}`를 추가로 사용합니다. `{{svg:system-map}}`처럼 Operation metadata에서 허용한 그림만 넣습니다. 그림 옆 설명은 같은 흐름을 문장으로 풀어 주어야 합니다. 초록빛 회색 종이, 잉크색 글자, 보라색 링크와 로컬 Pretendard·시스템 글꼴을 사용하며 외부 폰트나 CDN을 읽지 않습니다.

## Operation별 고정 작업실과 GitHub PR

KnowledgeOS 위키는 **`sites/knowledgeos` 브랜치와 `Sites/worktrees/knowledgeos/` 작업 폴더를 계속 재사용**합니다. 작은 업데이트마다 브랜치·폴더·PR을 새로 만들지 않습니다. 다른 Operation도 `sites/<id>`와 `Sites/worktrees/<id>/`를 사용합니다.

`Sites/worktrees/`는 `.gitignore`에 포함되는 로컬 작업 공간입니다. 모든 Sites worktree는 기본 Sites 저장소의 이 경로 아래에 만들며 Fabric의 `Tmp/`나 다른 worktree 안에 만들지 않습니다. 각 worktree는 저장소 전체의 작업 사본이지만, 일반 KnowledgeOS PR에서는 `knowledgeos/`만 수정합니다.

```sh
# 이미 만들어진 KnowledgeOS 작업실에서 계속 작업
cd /path/to/AgentFabric/Sites/worktrees/knowledgeos
git status
make build OPERATION=knowledgeos AGENTFABRIC_ROOT=/path/to/AgentFabric
make check OPERATION=knowledgeos AGENTFABRIC_ROOT=/path/to/AgentFabric
make test AGENTFABRIC_ROOT=/path/to/AgentFabric

# 혼자 사용하는 작업실에서 변경을 확인한 뒤 원고·생성 결과를 함께 커밋
git add knowledgeos/
git diff --cached --stat
git commit -m "docs(knowledgeos): 위키 갱신"
git push -u origin sites/knowledgeos
```

`sites/knowledgeos` → `main` PR 하나를 열고, 병합 전의 추가 수정은 같은 브랜치에 push합니다. 추가 커밋은 열린 PR에 자동으로 들어갑니다. 병합 후에도 고정 브랜치를 삭제하지 않습니다. GitHub에서는 **Create a merge commit** 방식을 권장하며, squash·rebase 병합을 했다면 기존 이력과 먼저 조정합니다.

```sh
# PR이 병합된 다음, 미커밋 변경이 없는 상태에서 다음 주기 준비
git -C /path/to/AgentFabric/Sites pull --ff-only origin main
cd /path/to/AgentFabric/Sites/worktrees/knowledgeos
git fetch origin
git merge origin/main
```

다음 업데이트 묶음은 같은 브랜치로 새 PR을 만듭니다. push·PR 병합·운영 서버 배포는 서로 별개이며 자동으로 실행하지 않습니다.

### 병렬 에이전트 작업이 필요할 때만 분리

고정 작업실은 한 통합 담당자만 수정합니다. 병렬 작업자는 현재 `sites/knowledgeos`에서 임시 브랜치를 만들고, 기본 Sites 저장소의 `worktrees/` 아래에 별도 작업실을 둡니다.

```sh
git -C /path/to/AgentFabric/Sites worktree add \
  -b task/knowledgeos-example \
  /path/to/AgentFabric/Sites/worktrees/knowledgeos-example \
  sites/knowledgeos
```

임시 브랜치의 검토된 원고 변경은 로컬에서 고정 브랜치로 통합합니다. 같은 파일의 충돌은 원고부터 해결하고, 최종 HTML·검색 색인·manifest는 고정 작업실에서 생성·검사한 뒤 함께 커밋합니다. 임시 브랜치마다 원격 push나 PR을 만들 필요는 없습니다. 작업이 모두 보존되고 미커밋 변경이 없는지 확인한 후 임시 worktree를 정리합니다.

초기 설치에서 고정 브랜치가 없다면 `git fetch origin` 후 `git worktree add -b sites/knowledgeos /path/to/AgentFabric/Sites/worktrees/knowledgeos origin/main`으로 한 번만 만듭니다. 원격에 이미 있다면 `git worktree add --track -b sites/knowledgeos /path/to/AgentFabric/Sites/worktrees/knowledgeos origin/sites/knowledgeos`를 사용합니다. 로컬 브랜치만 이미 있다면 `git worktree add /path/to/AgentFabric/Sites/worktrees/knowledgeos sites/knowledgeos`로 연결합니다.

공통 등록이나 표현을 바꾸면 명시적인 공통 변경으로 전체 생성·검사합니다. 원격 설정·push·PR 생성·merge·원격 브랜치 삭제는 소유자의 명시적 요청으로만 수행합니다.

## 로컬 제공과 비공개 Tailscale Serve

파일은 OperationKit의 **ExOps 정적 내보내기** 구현으로만 제공합니다. `make serve`는 표준 라이브러리만 쓰는 OperationKit을 호스트 Python 3.12+로 직접 실행하므로 정적 서빙에는 Docker 이미지가 필요하지 않습니다. `python -m http.server`로 Fabric 루트를 제공하지 않으며, 정적 전용 서버에는 Owner API나 두 번째 백엔드가 없습니다.

```sh
# 호스트에는 127.0.0.1:8766만 열립니다.
make serve AGENTFABRIC_ROOT=/path/to/AgentFabric

# 서버에서 tailnet으로 제공할 때 선택한 정확한 Host를 허용합니다.
make serve AGENTFABRIC_ROOT=/path/to/AgentFabric TAILNET_HOST=server.example.ts.net

# 별도 호스트 터미널에서 소유자가 명시적으로 실행합니다.
tailscale serve --bg http://127.0.0.1:8766
tailscale serve status
```

Tailscale Serve의 HTTPS 주소로 같은 비공개 tailnet에서 읽습니다. 접근 대상은 tailnet 정책으로 정하며 **Funnel이나 공개 인터넷 배포는 사용하지 않습니다.** 로그인·토큰 입력 체계는 추가하지 않습니다. 위 명령은 안내일 뿐 여기서 Serve, 서비스, 네트워크를 활성화하지 않습니다.

정적 서버는 호스트의 `127.0.0.1:$(PORT)` 루프백에만 직접 바인딩합니다. `PYTHON` 변수로 Python 실행 파일을 바꿀 수 있으며, `PORT`를 바꾸면 Serve의 목적지 포트도 같이 바꿉니다. 특정 소유자만 제공하려면 `OPERATION=knowledgeos`를 줄 수 있으며, 이 경우 다른 소유자·허브는 제공되지 않아 전체 AgentFabric 탐색은 사용할 수 없습니다. 전체 사이트 열람에는 범위를 생략합니다. 생성·merge 뒤 파일 목록을 다시 읽도록 **이 정적 서버만** 재시작하며 Operation Owner를 재시작할 필요는 없습니다.

## 확인 범위

`make check`는 재생성 결과의 일치, 모든 내부 링크와 heading, KnowledgeOS 인수·상태 기록의 연결, 원격 리소스 로딩 금지를 검사합니다. 브라우저에서 검색·키보드 탐색·모바일 폭·그림 확대·설명 가독성은 별도로 확인해야 합니다. 빌드·테스트 통과가 실제 Operation 실행이나 전달·검토 성공을 뜻하지 않습니다.
