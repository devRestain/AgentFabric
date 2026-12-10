# AgentFabric Core

Core는 AgentFabric의 **이식 가능한 계약 seed**다. 공통 계약과 의미, 생성된 스키마, Operation을 만들고 검사하는 도구를 제공한다. 실제 도메인 실행과 데이터, 권한, 효과는 각 Operation이 소유한다. Core 자체는 서비스를 시작하지 않으며 외부 계정이나 설치 패키지가 필요 없다.

## Core만으로 시작하기

Git, Make, Python 3.12+ 표준 라이브러리를 사용한다. `Core/`만 복사한 디렉터리에서 다음을 실행한다.

```sh
git init
python3 Core/tools/seed.py init .
python3 Core/tools/seed.py new Demo
python3 Core/tools/seed.py check Demo
make check
```

`init`은 catalog의 `host_layout.init_directories`와 `seed_profile.operation_structure.environment_files`에 따라 빠진 디렉터리와 환경 파일을 만들고, 기존 파일은 덮어쓰지 않는다. `new`는 Operation 문서와 채택 선언만 만든다. `Host/`, `OperationKit/`, `Sites/`는 선택적인 모노레포 구성 요소다. 호스트 프로비저닝은 Core 밖에서 관리한다. `Sites/`는 갱신이 중단된 레거시이며 seed에서 만들지 않고 새로 채택하지 않는다.

| 명령 | 하는 일 |
|---|---|
| `seed.py check [<OperationName>]` | 구조, 상태 원장, 채택 범위를 읽기 전용으로 검사한다. 이름을 생략하면 모든 Operation을 검사한다. |
| `seed.py check [<OperationName>] --records <dir>` | 같은 검사에 더해 디렉터리 바로 아래의 `<Type>.json` 또는 `<Type>.<name>.json` 파일을 검증한다. |
| `seed.py adopt <OperationName> <profile> [<range>]` | 채택 범위를 기록하거나 형식 1의 선언을 형식 2로 바꾼다. 선택 프로필은 `--role <role>`을 반복해 역할을 지정하고, 채택을 철회할 때는 범위나 역할 없이 `--remove`를 사용한다. 실행 환경이나 운영 상태를 바꾸지 않는다. |
| `seed.py validate <Type> <file…>` | 지정한 타입으로 로컬 JSON 기록을 검증한다. |

## 계약과 채택

| 층 | 위치와 변경 방식 |
|---|---|
| 계약 | `contracts/`, 생성된 `schemas/*.schema.json`과 `ontology/common.generated.json`. 프로필별로 버전을 관리하며 계약 파일의 지문을 `release/manifest.json`에 고정한다. |
| 도구·seed | `tools/`, `templates/`. 별도 버전 없이 최신본을 사용하며 변경은 테스트로 검증한다. |
| 안내 | `AGENTS.md`, `README.md`, `docs/`, `.agents/skills/`. 별도 버전이나 재채택 없이 일반 검토로 바꾼다. |

`kernel`은 필수다. Operation은 실제 구현한 기능에 따라 `interop`(Operation 간 요청), `experience`(경험 교환), `work`(지속 실행), `exops`(외부 접점)만 선택해 추가한다. `config/core-adoption.json`의 형식은 `2`이며, 구현한 프로필과 역할에만 `^MAJOR.MINOR` 범위를 선언한다. 현재 major가 같고 지정한 minor 이상이거나, 선언한 major가 해당 프로필의 `previous_majors`에 있으면(이때 minor는 무관) 범위를 충족한다. 예정된 기능은 `PROJECT_STATE.md`의 목표로 남긴다. Core 전체 번호는 표시용이며 채택 판정에 쓰지 않는다.

호환되는 추가나 `stable` 승격은 해당 프로필의 minor, `draft` 변경은 patch, `stable`의 파괴적 변경은 major다. major 전환 때는 이전 major를 `previous_majors`에 넣고, 각 Operation을 이전한 뒤 더 이상 이를 선언한 Operation이 없으면 목록에서 뺀다. `check`는 목록을 통해서만 충족하는 범위에 이전 안내를 출력하고, 충족하지 못하는 범위는 실패로 처리한다. `adopt`는 변경하는 항목만 유효해야 하며, 나머지 유효하지 않거나 충족되지 않은 항목에는 경고를 출력한다. 이전 major의 선언을 허용해도 기록을 과거 스키마로 검사하지는 않는다. 안내·도구·템플릿 변경에 계약 릴리스는 필요 없다.

계약을 바꿀 때는 [catalog](contracts/catalog.json)를 먼저 편집하고 `release.py generate`로 파생 파일을 만든다. `release.py compat`는 `origin/main`(없으면 `main`)의 이력에서 `release/manifest.json`을 마지막으로 바꾼 Git 커밋과 비교한다. 그 이력에 해당 커밋이 없으면 저장소 전체에서 찾으며, `--base <git-rev>`로 비교 기준을 지정할 수 있다. `release.py bump <profile> <patch|minor|major>`로 버전을 올리고 `release.py freeze`로 고정한다. 하위 명령 없이 `python3 Core/tools/release.py`를 실행해 계약 지문과 생성 파일을 검증한다.

## 다음에 읽을 자료

- [공통 Operation 규칙](docs/OPERATION_RULES.md)과 [작성 지침](docs/OPERATION_AUTHORING.md): 소유권, 실제 구현에 맞는 채택, 검증의 출발점.
- [환경 배치](docs/HOST_LAYOUT.md)와 [이식성](docs/OWNERSHIP_AND_PORTABILITY.md): 분리 가능한 상태, 재생성할 실행 환경, 다시 연결할 호스트 자원의 구분.
- [상태 원장](docs/OPERATION_STATE.md)과 [seed 템플릿](templates/README.md): 초기 문서와 근거를 기록하는 방법.
- [공통 온톨로지](ontology/README.md): 용어가 속한 프로필과 수신자의 로컬 의미 검증.
- [Core 작업 지침](AGENTS.md): 디렉터리별 책임, 계약 변경 및 검증 절차.
