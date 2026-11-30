# AgentFabric Sites

AgentFabric과 각 Operation을 설명하는 HTML 게시 디렉터리입니다. 실행 대시보드가 아니라, 비개발자도 **목적 → 처리 흐름 → 코드 근거**를 따라 읽는 기술 문서입니다.

- `/`: AgentFabric과 Operation 목록
- `/<operation_id>/`: 각 Operation 소개 (예: `/knowledgeos/`)
- `/<operation_id>/wiki/`: 반드시 제공하는 기술 위키
- 사용 화면·실시간 상태·콘솔: 실제로 구현·연결한 경우에만 추가합니다. 현재 등록된 표면은 소개와 위키뿐입니다.

새 Operation을 추가할 때는 저장소 루트에서 `python3 Core/tools/seed.py new <OperationName> [--id <id>]`를 실행해 `Operations/<OperationName>/`과 `Sites/<id>/` 네임스페이스, `sites.json` 등록을 함께 생성합니다. 등록된 모든 Operation은 `Operations/` 아래에 소유 소스를 가집니다. KnowledgeOS는 기존 19개 해설과 검색·목차·기능별 인수 연결을 유지합니다.

## 사이트 연결 원칙

AgentFabric 전역 홈페이지에서 Operation을 선택하고, 해당 Operation 홈페이지에서 위키·콘솔·목적별 사용 화면으로 들어갑니다. Operation 홈페이지는 그 Operation의 공통 입구이며, 각 하위 화면에는 Operation 홈페이지와 전역 홈페이지로 돌아가는 탐색 경로를 둡니다.

경로는 `/<operation_id>/` 아래에 모읍니다. 현재의 `/` → `/knowledgeos/` → `/knowledgeos/wiki/` 구조를 다른 표면에도 적용합니다. 향후 콘솔이 구현되면 `/knowledgeos/console/`처럼 연결할 수 있지만, 지금 존재하는 화면처럼 링크하거나 빈 페이지를 만들지는 않습니다. 위키는 필수이고 콘솔·사용 화면은 필요할 때만 추가합니다.

현재 생성기는 소개와 위키만 지원합니다. 새 표면을 실제로 추가할 때 소유 `site.json`, 생성기와 정확한 내보내기 목록을 함께 확장합니다. 탐색 구조는 실행 권한을 부여하지 않으며, 사용 화면의 요청·변경은 계속 소유 Operation의 ExOps 경계를 따릅니다.

## 어디를 고치나요?

| 위치 | 역할 |
|---|---|
| `sites.json` | 등록된 Operation ID와 공통 허브 구성 |
| `<id>/site.json` | 소유자, 원본 소스 위치, 현재 표면, 선별 공개 파일 목록, 위키 목차 |
| `<id>/_source/*.md` | 해당 Operation이 책임지는 유일한 위키 설명 원고 |
| `<id>/_diagrams.py` | 해당 Operation이 소유하는 인라인 SVG 다이어그램 렌더러(`DIAGRAMS`) |
| `<id>/_adapter.py` | 해당 Operation이 선택적으로 소유하는 명세(인수·상태) 어댑터 |
| `<id>/wiki/` | 생성된 HTML·검색 색인·공통 문서 자산 |
| `<id>/source/` | 명시적으로 선별한 코드·명세의 이스케이프된 텍스트 사본 |
| `<id>/export-manifest.json` | 이 Operation이 실제 제공할 파일의 정확한 목록 |
| `export-manifest.json` | 허브 파일 목록과 읽을 Operation별 manifest의 명시적 등록 |
| `content/site.css` | 허브·소개 페이지의 공통 표현 |
| `build_sites.py`, `site_checks.py` | 생성·신선도·링크·공개 경계 검사 |

공통 Markdown 렌더러와 CSS·검색·탐색·범용 SVG 캔버스 기본 요소(`SvgCanvas`)는 공통 라이브러리인 `../OperationKit/src/operationkit/wiki*`에 있으며, Operation별 다이어그램(`_diagrams.py`)과 선택적 어댑터(`_adapter.py`)는 각 `<id>/` 아래에서 `site.json` 설정으로만 연결합니다. KnowledgeOS 인수·상태 문법은 `site.json`의 선택적 adapter로 켜며 다른 Operation에 강제하지 않습니다. 원고의 상대 근거 링크는 소유 Operation 루트 기준(`source_base: "."`)으로 해석하지만, 실제 출력은 이 디렉터리 안의 선별 사본으로만 연결됩니다.

코드 근거는 실행 가능한 원본 파일이 아니라 `<pre><code>` 텍스트 뷰입니다. 문서 안의 추가 링크는 원문 텍스트이며 자동으로 다른 파일을 내보내지 않습니다. State·Vault·자격 증명·저장소 전체를 제공하지 않습니다. `PROJECT_STATE.md`는 명시적으로 선별한 개발 근거 문서이지 실제 Owner State 디렉터리가 아닙니다.

## 작업 흐름과 스킬

원고는 평문 Markdown과 `[[page]]`, `{{sources}}`, `{{map}}`을 사용합니다. KnowledgeOS는 선택한 adapter를 통해 `{{acceptance:C1}}`, `{{state:evidence}}`를 추가로 사용하며, 그림은 `{{svg:system-map}}`처럼 Operation metadata에서 허용한 항목만 넣고 본문으로 같은 흐름을 풀어 줍니다. 외부 폰트나 CDN 없이 로컬 Pretendard·시스템 글꼴을 사용합니다.

- **생성·검사**: `Sites/`는 Docker 없이 호스트 Python 3.12+ 표준 라이브러리와 `../OperationKit/src`로 동작·검증합니다. `build_sites.py`는 저장소 루트를 직접 기준으로 삼으므로 별도 경로 환경 변수나 루트 재정의 옵션 없이 `make -C Sites test`, `make -C Sites check`, `make -C Sites build`를 실행합니다. 일반 Operation 수정은 `OPERATION=<id>` 범위로 실행하고, 최초 생성이나 공통 등록·허브·생성기·자산 변경 시에만 전체 생성을 실행합니다. 전체 생성은 허브와 등록된 모든 Operation을 재생성합니다.
- **브랜치·worktree와 PR**: 루트 `AGENTS.md`의 Git 작업 흐름을 따릅니다(`Sites/<operation_id>`·`Sites/_shared` 작업 브랜치는 게시할 Operation 변경이 해당 Operation 스트림 `dev/<operation_id>`에 병합된 뒤 열고(`Sites/_shared`는 `dev/structure`), `Tmp/worktrees/` 아래 worktree에서 작업하며, 독립적으로 승인 가능한 변경당 PR 하나 — Operation 소스 변경과 해당 `Sites/` 갱신을 같은 PR에 함께 담을 수 있습니다).
- **외부 작업 경계**: 원격 설정·push·PR 생성·병합·원격 브랜치 삭제·운영 배포는 서로 별개입니다. `branch-flow` 주기 끝의 해당 스트림(`dev/<stream>`) push와 `main` 대상 PR 생성·갱신만 소유자의 상시 승인으로 자동 수행하고, 나머지는 소유자의 명시적 요청으로만 수행합니다.

단계별 위키 작성·생성·검증·커밋·보고 절차는 저장소 루트 스킬 [`../.agents/skills/operation-wiki/SKILL.md`](../.agents/skills/operation-wiki/SKILL.md) (`operation-wiki`)에 정리되어 있으며 모든 Operation 위키에 적용됩니다. Sites 규범 정책은 [AGENTS.md](AGENTS.md)가, 모노레포 Git 정책은 루트 `AGENTS.md`와 `branch-flow` 스킬이 소유하며, 스킬은 실행 절차서일 뿐 추가 권한을 부여하지 않습니다.

## 정적 제공과 확인 범위

파일은 Docker 이미지 없이 호스트 Python 3.12+와 OperationKit의 **ExOps 정적 내보내기**(`make -C Sites serve`)로만 제공합니다. 서버는 호스트 루프백(`127.0.0.1`)에만 바인딩해 manifest에 등록된 파일만 제공하며, Owner API나 두 번째 백엔드를 두지 않습니다. 비공개 tailnet 공유 시에는 `TAILNET_HOST` 지정과 소유자의 별도 호스트 Tailscale Serve 실행이 필요하며, **Funnel이나 공개 인터넷 배포, Operation Owner 자동 기동은 사용하지 않습니다.** 생성·병합 후에는 정적 Sites 서버만 재시작합니다.

`make -C Sites check`는 등록된 모든 Operation의 게시된 manifest·SHA-256·내부 링크·heading·원격 리소스 로딩 금지와 재생성 결과 일치, 선택적 adapter의 인수·상태 연결까지 함께 검증합니다. 검색·키보드 탐색·좁은 화면·그림 조작·설명 가독성은 브라우저에서 별도로 확인해야 하며, 빌드·정적 검사 통과가 실제 Operation 실행이나 전달·검토 성공을 뜻하지 않습니다.
