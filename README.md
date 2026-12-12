# AgentFabric

AgentFabric의 공통 계약과 Operation seed, 공통 구현, Operation 소스와 Sites 표현을 하나의 Git 저장소에서 관리하는 monorepo입니다. 한 기능에 필요한 계약·구현·소비자·문서 변경을 하나의 커밋과 하나의 PR로 검토할 수 있습니다.

## 디렉터리

| 경로 | 역할 | Git 추적 |
|---|---|---|
| `Core/` | 이식 가능한 seed: profile별로 버전을 매기는 계약(catalog·schema·ontology), 작성 지침, 템플릿, 그리고 환경 준비·Operation 생성·채택·검사 도구(`Core/tools/`). `Core/`만 복사해도 다른 기기에서 Operation을 만들 수 있음 | 추적 |
| `Operations/` | Core에서 생성한 Operation 소스. `KnowledgeOS/`와, 경험을 받아 소유자 선호를 정리할 예정인 LemnosIsland(HermesTrace 대체)가 기반 Operation | 추적 |
| `OperationKit/` | Operation과 Sites가 함께 쓰는 Python 구현. 표준 라이브러리를 사용하며, 선택 모듈 `graphrun`만 Temporal과 LangGraph를 사용함 | 추적 |
| `Sites/` | 레거시 정적 게시물. 기존 내용은 동결되어 갱신하지 않으며, 새 Operation은 Sites를 만들지 않음 | 추적 |
| `Host/` | 공유 Temporal, 격리된 Hermes 런타임, Operation별 아웃바운드 Discord 알림 transport를 설치하는 선택적 호스트 준비 도구 (Core 릴리스와 별개) | 추적 |
| `States/` | Operation과 시스템의 실행 상태 | 디렉터리만 추적, 내용은 머신 소유 |
| `Vaults/` | 지식 Vault (`Vaults/Specs`는 ProductForge의 명세 저장소). 별도 private 저장소를 이 아래에 clone | 디렉터리만 추적, 내용은 머신 소유 |
| `Runtimes/` | 재구성 가능한 설치물 (`Host/`가 만드는 Temporal·Hermes 런타임 포함) | 디렉터리만 추적, 내용은 머신 소유 |
| `Tmp/` | 실험·중간 산출물·linked worktree (`Tmp/worktrees/`) | 디렉터리만 추적, 내용은 머신 소유 |

무시 규칙은 루트 `.gitignore` 하나에만 있습니다.

## 새 머신에서 시작하기

```sh
git clone git@github.com:devRestain/AgentFabric.git
cd AgentFabric
# 필요한 Vault 저장소는 Vaults/ 아래에 별도로 clone 합니다. 예:
# git clone <vault-repository> Vaults/KnowledgeHub
make check
```

clone만으로 표준 디렉터리 구조가 준비됩니다. 공유 서비스가 필요하면 `Host/README.md`를 따릅니다.

## 새 Operation 만들기

```sh
python3 Core/tools/seed.py new <OperationName> --id <operation_id>
python3 Core/tools/seed.py adopt <OperationName> <profile> --role <role>   # 실제로 구현한 profile만
python3 Core/tools/seed.py check <OperationName>
```

Core가 정한 공통 구조(안내·지침·`PROJECT_STATE.md`·Core 채택 범위)가 만들어집니다. 모든 Operation이 지키는 공통 규칙은 `Core/docs/OPERATION_RULES.md`에 한 번만 있습니다.

## 검증

- `make check`: Core 계약 지문·호환성·도구 테스트, 모든 Operation의 구조·채택 범위·`PROJECT_STATE.md`, OperationKit·Host·Sites 테스트와 동결된 Sites 게시물 검사를 호스트의 Python 3.12+로 실행합니다.
- Operation 전용 테스트는 해당 디렉터리에서 실행합니다. 예: `make -C Operations/KnowledgeOS image-build test` (Docker 필요).

## 작업 방식

작업 지침과 브랜치·worktree·PR 규칙은 [AGENTS.md](AGENTS.md)에 있습니다. 각 구성 요소의 세부 지침은 해당 디렉터리의 `AGENTS.md`를 따릅니다.

반복되는 작업 절차(브랜치 흐름, Operation 생성, 계약 변경, 상태 원장, 호스트 준비, 게시 등)는 하네스 중립 Agent Skills로 정리되어 있습니다. 어떤 하네스를 어떤 역할에 쓰는지는 루트 [AGENTS.md](AGENTS.md)의 Harness roles 절에 있습니다. 스킬은 해당 구성 요소의 `.agents/skills/<이름>/SKILL.md`에 있고, 전체 목록과 사용 시점은 루트 [AGENTS.md](AGENTS.md)의 Skills 절에 있습니다. 스킬은 절차서이며 정책이나 권한은 각 `AGENTS.md`가 소유합니다.
