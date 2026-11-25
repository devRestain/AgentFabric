# AgentFabric Sites

AgentFabric과 각 Operation을 설명하는 하나의 HTML 모노레포입니다. 실행 대시보드가 아니라, 비개발자도 **목적 → 처리 흐름 → 코드 근거**를 따라 읽는 기술 문서입니다.

- `/`: AgentFabric과 Operation 목록
- `/knowledgeos/`, `/hermestrace/`: 각 Operation 소개
- `/<operation_id>/wiki/`: 반드시 제공하는 기술 위키
- 사용 화면·실시간 상태·콘솔: 실제로 구현·연결한 경우에만 추가합니다. 현재 등록된 표면은 소개와 위키뿐입니다.

KnowledgeOS의 기존 19개 해설과 검색·목차·기능별 인수 연결을 유지합니다. HermesTrace는 현재 수신 코드의 접수·영수증·Inbox 재구성을 설명하며, 검토·승격·배포 백엔드가 있다고 주장하지 않습니다.

## 사이트 연결 원칙

AgentFabric 전역 홈페이지에서 Operation을 선택하고, 해당 Operation 홈페이지에서 위키·콘솔·목적별 사용 화면으로 들어갑니다. Operation 홈페이지는 그 Operation의 공통 입구이며, 각 하위 화면에는 Operation 홈페이지와 전역 홈페이지로 돌아가는 탐색 경로를 둡니다.

경로는 `/<operation_id>/` 아래에 모읍니다. 현재의 `/` → `/knowledgeos/` → `/knowledgeos/wiki/` 구조를 다른 표면에도 적용합니다. 향후 콘솔이 구현되면 `/knowledgeos/console/`처럼 연결할 수 있지만, 지금 존재하는 화면처럼 링크하거나 빈 페이지를 만들지는 않습니다. 위키는 필수이고 콘솔·사용 화면은 필요할 때만 추가합니다.

현재 생성기는 소개와 위키만 지원합니다. 새 표면을 실제로 추가할 때 소유 `site.json`, 생성기와 정확한 내보내기 목록을 함께 확장합니다. 탐색 구조나 브랜치 이름은 실행 권한을 부여하지 않으며, 사용 화면의 요청·변경은 계속 소유 Operation의 ExOps 경계를 따릅니다.

## 어디를 고치나요?

| 위치 | 역할 |
|---|---|
| `sites.json` | 등록된 Operation ID와 공통 허브 구성 |
| `<id>/site.json` | 소유자, 원본 소스 위치, 현재 표면, 선별 공개 파일 목록, 위키 목차 |
| `<id>/_source/*.md` | 해당 Operation이 책임지는 유일한 위키 설명 원고 |
| `<id>/_diagrams.py` | 해당 Operation이 소유하는 인라인 SVG 다이어그램 렌더러(`DIAGRAMS`) |
| `<id>/_adapter.py` | 해당 Operation이 선택적으로 소유하는 명세·소유 트리 검사 어댑터 |
| `<id>/wiki/` | 생성된 HTML·검색 색인·공통 문서 자산 |
| `<id>/source/` | 명시적으로 선별한 코드·명세의 이스케이프된 텍스트 사본 |
| `<id>/export-manifest.json` | 이 Operation이 실제 제공할 파일의 정확한 목록 |
| `export-manifest.json` | 허브 파일 목록과 읽을 Operation별 manifest의 명시적 등록 |
| `content/site.css` | 허브·소개 페이지의 공통 표현 |
| `build_sites.py`, `site_checks.py` | 생성·신선도·링크·공개 경계 검사 |

공통 Markdown 렌더러와 CSS·검색·탐색·범용 SVG 캔버스 기본 요소(`SvgCanvas`)는 별도 재사용 구현인 `../OperationKit/src/operationkit/wiki*`에 있으며, Operation별 다이어그램(`_diagrams.py`)과 선택적 어댑터(`_adapter.py`)는 각 `<id>/` 아래에서 `site.json` 설정으로만 연결합니다. KnowledgeOS 인수·상태 문법은 `site.json`의 선택적 adapter로 켜며 다른 Operation에 강제하지 않습니다. 원고의 KnowledgeOS 상대 근거 링크는 소유 소스 트리 기준 `docs/wiki`를 기준으로 해석하지만, 실제 출력은 이 저장소 안의 선별 사본으로만 연결됩니다.

코드 근거는 실행 가능한 원본 파일이 아니라 `<pre><code>` 텍스트 뷰입니다. 문서 안의 추가 링크는 원문 텍스트이며 자동으로 다른 파일을 내보내지 않습니다. State·Vault·자격 증명·저장소 전체를 제공하지 않습니다. `PROJECT_STATE.md`는 명시적으로 선별한 개발 근거 문서이지 실제 Owner State 디렉터리가 아닙니다.

## 작업 흐름과 스킬

원고는 평문 Markdown과 `[[page]]`, `{{sources}}`, `{{map}}`을 사용합니다. KnowledgeOS는 선택한 adapter를 통해 `{{acceptance:C1}}`, `{{state:evidence}}`를 추가로 사용하며, 그림은 `{{svg:system-map}}`처럼 Operation metadata에서 허용한 항목만 넣고 본문으로 같은 흐름을 풀어 줍니다. 외부 폰트나 CDN 없이 로컬 Pretendard·시스템 글꼴을 사용합니다.

- **생성·검사**: `Sites`는 하위 Operation의 Docker 이미지나 체크아웃 유무와 무관하게 Python 3.12+ 표준 라이브러리와 형제 `OperationKit`만으로 동작·검증됩니다. `make test`와 `make check`(게시된 manifest·SHA-256·링크·정적 자산 검사)는 `AGENTFABRIC_ROOT`나 `Operations/*` 없이도 실행되며, 소유 소스를 바탕으로 다시 생성하거나 소유 소스 대비 최신성을 강제 검사할 때만 `AGENTFABRIC_ROOT`와 `REQUIRE_SOURCES=1`을 지정합니다. 공통 렌더러 작업 시에만 `OPERATIONKIT_ROOT`를 별도 지정합니다. 일반 Operation 수정은 `OPERATION=<id>` 범위로 실행하고, 최초 생성이나 공통 등록·허브·생성기·자산 변경 시에만 전체 생성을 실행합니다. (`Operations/KnowledgeOS`의 `make wiki`/`make wiki-check`도 이 생성기의 `--operation knowledgeos` 호출이며, 예전 `docs/wiki/*.html` 원고는 유지하지 않습니다.)
- **고정 브랜치·worktree와 PR**: 유지 표면마다 고정 브랜치 `<operation_id>/<site_name>`과 기본 Sites 저장소 아래 고정 worktree `Sites/worktrees/<operation_id>-<site_name>/`를 재사용합니다(`sites/` 접두어나 단독 `<operation_id>` 부모 브랜치 미사용). 병렬 편집이 필요할 때만 임시 worktree를 같은 `Sites/worktrees/` 아래에 분리해 로컬로 통합하며, 표면당 열린 PR 하나를 유지하고 병합 후에도 고정 브랜치를 보존합니다. 현재 빌드·manifest는 Operation 단위이므로 같은 Operation의 여러 표면이 공유하는 `site.json`과 내보내기 목록은 담당자끼리 조정합니다.
- **외부 작업 경계**: 원격 설정·push·PR 생성·병합·원격 브랜치 삭제·운영 배포는 서로 별개이며 소유자의 명시적 요청으로만 수행합니다.

단계별 명령, worktree 생성·갱신·정리, 병렬 통합, PR 절차는 프로젝트 로컬 스킬 [`.omp/skills/sites-workflow/SKILL.md`](.omp/skills/sites-workflow/SKILL.md) (`sites-workflow`)에 정리되어 있습니다. 규범 정책은 [AGENTS.md](AGENTS.md)가 소유하며, 스킬은 실행 절차서일 뿐 추가 권한을 부여하지 않습니다. OMP는 이 프로젝트에서 새로 시작하거나 다시 불러온 세션에서 프로젝트 로컬 `.omp/skills/`의 스킬을 자동으로 발견합니다.

## 정적 제공과 확인 범위

파일은 Docker 이미지 없이 호스트 Python 3.12+와 OperationKit의 **ExOps 정적 내보내기**(`make serve`)로만 제공합니다. 서버는 호스트 루프백(`127.0.0.1`)에만 바인딩해 manifest에 등록된 파일만 제공하며, Owner API나 두 번째 백엔드를 두지 않습니다. 비공개 tailnet 공유 시에는 `TAILNET_HOST` 지정과 소유자의 별도 호스트 Tailscale Serve 실행이 필요하며, **Funnel이나 공개 인터넷 배포, Operation Owner 자동 기동은 사용하지 않습니다.** 생성·병합 후에는 정적 Sites 서버만 재시작합니다.

`make check`는 게시된 manifest·SHA-256·내부 링크·heading·원격 리소스 로딩 금지를 기본 검사하며, 소유 소스 체크아웃이 주어진 경우 재생성 결과 일치와 선택적 adapter의 인수·상태 연결까지 함께 검증합니다(`REQUIRE_SOURCES=1`이면 소유 체크아웃 부재 시 실패). 검색·키보드 탐색·좁은 화면·그림 조작·설명 가독성은 브라우저에서 별도로 확인해야 하며, 빌드·정적 검사 통과가 실제 Operation 실행이나 전달·검토 성공을 뜻하지 않습니다.
