# AgentFabric

AgentFabric의 공통 계약, 공통 구현, Operation 소스와 Sites 표현을 하나의 Git 저장소에서 관리하는 monorepo입니다. 한 기능에 필요한 계약·구현·소비자·문서 변경을 하나의 커밋과 하나의 PR로 검토할 수 있습니다.

## 디렉터리

| 경로 | 역할 | Git 추적 |
|---|---|---|
| `Core/` | 정적 계약 계층: catalog, schema, ontology, 작성 지침, 템플릿, 릴리스 manifest | 추적 |
| `OperationKit/` | Operation과 Sites가 함께 쓰는 표준 라이브러리 전용 Python 구현 | 추적 |
| `Operations/` | Operation 소스 (`Operations/KnowledgeOS/` 등). 각자 실행 환경·lockfile·테스트·`PROJECT_STATE.md`를 가짐 | 추적 |
| `Sites/` | Fabric 허브와 Operation별 랜딩·위키 HTML. 내용의 논리적 소유자는 각 Operation | 추적 |
| `Validation/` | Core 밖에 두어야 하는 개발용 검증기·생성기 (Core 릴리스 manifest, `PROJECT_STATE.md` 검증) | 추적 |
| `States/` | Operation과 시스템의 실행 상태 | 디렉터리만 추적, 내용은 머신 소유 |
| `Vaults/` | 지식 Vault. 별도 private Vault 저장소를 이 아래에 clone | 디렉터리만 추적, 내용은 머신 소유 |
| `Runtimes/` | 재구성 가능한 설치물 | 디렉터리만 추적, 내용은 머신 소유 |
| `Tmp/` | 실험·중간 산출물·linked worktree (`Tmp/worktrees/`) | 디렉터리만 추적, 내용은 머신 소유 |

`Services/temporal/`(Core bootstrap이 만드는 Temporal 서비스 자산)도 머신 소유이므로 추적하지 않습니다. 무시 규칙은 루트 `.gitignore` 하나에만 있습니다.

## 새 머신에서 시작하기

```sh
git clone git@github.com:devRestain/AgentFabric.git
cd AgentFabric
# 필요한 Vault 저장소는 Vaults/ 아래에 별도로 clone 합니다. 예:
# git clone <vault-repository> Vaults/KnowledgeHub
make check
```

clone만으로 표준 디렉터리 구조가 준비되므로 별도의 디렉터리 생성 스크립트나 경로 설정 파일이 필요하지 않습니다.

## 검증

- `make check`: Core 릴리스 manifest, 각 Operation의 `PROJECT_STATE.md`, OperationKit 테스트, Sites 테스트와 게시물 검사를 호스트의 Python 3.12+로 실행합니다.
- Operation 전용 테스트는 해당 디렉터리에서 실행합니다. 예: `make -C Operations/KnowledgeOS image-build test` (Docker 필요).

## 작업 방식

작업 지침과 브랜치·worktree·PR 규칙은 [AGENTS.md](AGENTS.md)에 있습니다. 각 구성 요소의 세부 지침은 해당 디렉터리의 `AGENTS.md`를 따릅니다.
