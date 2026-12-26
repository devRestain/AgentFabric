# OperationKit

`OperationKit`은 AgentFabric 모노레포(`OperationKit/`)의 공용 Python 3.12+ 라이브러리입니다. 각 Operation(`../../OperationKit` 경로 의존성)과 `Sites/`가 선택적으로 사용하며, 어떤 Operation이나 `Core/` 코드도 import하지 않습니다. 런타임과 테스트는 표준 라이브러리만 사용합니다. 유일한 예외인 `operationkit.graphrun`과 `tests/graphrun/`은 사용 Operation이 고정한 `temporalio`, `temporalio-langgraph`, `langgraph` 환경에서 실행합니다. 라이브러리는 별도 의존성, extra, 데몬, 자체 상태 저장소, 컨테이너 이미지를 두지 않습니다. Experience 송신 저널과 Git 저장소는 호출자가 명시한 비공개 Operation 디렉터리에만 둡니다.

## 내용과 책임

| 모듈 | 제공하는 것 | 제공하지 않는 것 |
| --- | --- | --- |
| `canonical` | Operation 공통 canonical JSON, SHA-256 | 새 상태나 다른 해시 규약 |
| `core` | 호출한 쪽이 넘긴 경로에서 채택한 Core 파일 읽기: manifest 변조 검사, 형식 2 범위·직전 major 확인, profile별 pin, schema·limits 조회 | `Core/` 코드 import, 넘기지 않은 경로 읽기 |
| `versions` | `(profile, version, record_type)` 기준 불변 스키마 레지스트리. 호출자가 허용하고 등록한 정확한 버전의 검증 함수만 한 번 호출하며, 그 외에는 `UNSUPPORTED_CONTRACT` | JSON Schema 검증 엔진, 이전 버전 스키마 검색, 다른 버전으로 재검증 |
| `limits` | 제공자 사용량 관찰값 해석, 한도에 따른 진행·우회·대기·판단 불가 결정과 그 기록 | 네트워크 호출, 토큰, subprocess, 저장, 재시도 |
| `models` | 모델 역할 바인딩 검증·교체·조회, Markdown 모델 가이드 해석과 레지스트리 대조, 확정된 작업 특성·비용에 따른 후보 순위 및 `allow`일 때만 사용 결정 | 후보 실행 권한 부여, 작업 특성 추론, 모델 호출 |
| `usage` | 호출자가 넘긴 토큰으로 Anthropic·Codex 사용량 조회와 관찰값 변환, 명시한 pi `auth.json`에서 액세스 자격 증명 읽기 | 기본 자격 증명 경로 탐색, 토큰 갱신, 저장, 재시도 |
| `work` | WorkSpec·승인 영수증 검증과 조립, Work 선후관계 판단, work v3 GraphSpec 검증·digest, 실행 계획과 실행 기록 계산 | Temporal·LangGraph import, I/O, 승인 여부의 판단, 효과 실행 |
| `graphrun` (선택) | 검증된 work v3 계획을 Temporal Workflow 안에서 LangGraph로 실행, 실행 기록과 Mermaid 도식 생성 | LangGraph 체크포인터, 효과 실행·영수증 저장, 할당 승인 |
| `exops` | Req, Router, 로컬 HTTP 서버, Host/Origin·JSON 경계 | 요청을 승인하거나 다른 Owner의 효과를 실행하는 권한 |
| `sites` | 지정된 정적 루트에서 허용된 파일과 디렉터리의 `index.html`을 GET/HEAD로 제공 | 디렉터리 목록, API 중계, State·자격 증명 제공 |
| `interops` | 크기 제한·HMAC 프레이밍, 단일 Unix socket 교환, 명시적 발신자 grant 검사 | 재시도, 영수증 저장, Experience 구현 |
| [`mailbox`](docs/MAILBOX.md) | Experience용 Git 프레임, 서명 이력 검증, 비밀 검사, 발행 관찰과 결과 대조 | 자격 증명 저장, 스케줄링, 수락·채택 결정 |
| [`experience`](docs/MAILBOX.md) | 이벤트를 로컬에 기록하고 호출 시에만 발행·재시도·결과 대조, 공개 전 마스킹·비밀 검사 | 이벤트 탐색, 스케줄링, 수신·채택 결정, 알림 전송 소유권 |
| `notify` | 순수 알림 텍스트 렌더링(≤2000자, 절단 표시), Host `notify.py`(`send`·`thread`) 인자 구성, 종료 코드·영수증 분류 | subprocess 실행, 네트워크 호출, 토큰·상태 저장, 재시도 |

Operation별 route·admission·effect 실행·자격 증명·tool 정책·프로필 저장은 소유 Operation에 남습니다. 프런트엔드는 `Sites/`에 둡니다.

work v3 검증은 기본적으로 평가자의 실행기를 분리하며, `evaluator_independence: "role"`에서는 `evaluator_role`과 팀의 `manager_role` 또는 Officer의 `officer_role`이 Core 식별자여야 하고 평가자 역할이 바인딩된 역할 및 모든 태스크의 `role_id`와 다르면 실행기를 공유할 수 있습니다.

`usage`가 호출하는 두 사용량 API는 문서화되지 않아 바뀔 수 있습니다. 호출자는 `pi auth print-bearer-token --provider <p>`로 새 토큰을 얻을 수 있습니다. 조회에 실패하면 `UsageUnavailable`을 사용량 판단 불가로 처리합니다.

## 역할별 모델 선택

역할 바인딩 파일 형식은 [`operationkit.models` 모듈 docstring](src/operationkit/models.py), Admission과 Work 실행 중의 바인딩 규칙은 [Core 실행 모델](../Core/docs/EXECUTION_MODEL.md#work-and-immutable-segments)을 참고하세요.

## 설치와 검증

기본 테스트는 Python 3.12+ 표준 라이브러리(`unittest`)만으로 실행합니다. `graphrun` 테스트는 아래 별도 명령으로 실행합니다.

```sh
# OperationKit/ 안에서 전체 검증
make test

# 모노레포 루트에서 실행
make -C OperationKit test

# 특정 테스트 파일만 실행
make test TESTS='tests/test_exops.py tests/test_sites.py tests/test_interops.py tests/test_work.py'

# 다른 Python 인터프리터 지정
make test PYTHON=python3.12

# 사용 Operation의 고정 환경에서만 실행 (모노레포 루트)
make -C OperationKit test-graphrun PYTHON=/path/to/consumer/venv/bin/python
```

모노레포 안의 Operation은 `pyproject.toml`에서 `../../OperationKit` 경로 의존성으로 이 패키지를 참조하며, OperationKit은 어떤 Operation에도 의존하지 않습니다.

## Sites and ExOps

정적 Sites 서버는 요청마다 루트 안의 허용된 일반 파일만 열며 숨김 경로, `_`로 시작하는 경로, 경로 순회와 symlink는 거부합니다. HTML에는 Sites 전용 Content Security Policy를 보냅니다. 명령과 공개 범위는 [Sites](../Sites/README.md)를 참고하세요.

Owner API의 `ExposurePolicy`는 기본 루프백 바인딩, 추가 `Host`와 `Origin` 허용값을 설정합니다. 이 검사는 요청 승인이나 실행 권한을 부여하지 않습니다.
