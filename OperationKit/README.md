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
| `sites` | 생성된 `export-manifest.json`에 명시된 파일만 GET/HEAD 제공 | 디렉터리 목록, 소스 원본 전체 공개, State·자격 증명 제공 |
| `interops` | 크기 제한·HMAC 프레이밍, 단일 Unix socket 교환, 명시적 발신자 grant 검사 | 재시도, 영수증 저장, Experience 구현 |
| [`mailbox`](docs/MAILBOX.md) | Experience용 Git 프레임, 서명 이력 검증, 비밀 검사, 발행 관찰과 결과 대조 | 자격 증명 저장, 스케줄링, 수락·채택 결정 |
| [`experience`](docs/MAILBOX.md) | 이벤트를 로컬에 기록하고 호출 시에만 발행·재시도·결과 대조, 공개 전 마스킹·비밀 검사 | 이벤트 탐색, 스케줄링, 수신·채택 결정, 알림 전송 소유권 |
| `notify` | 순수 알림 텍스트 렌더링(≤2000자, 절단 표시), Host `notify.py`(`send`·`thread`) 인자 구성, 종료 코드·영수증 분류 | subprocess 실행, 네트워크 호출, 토큰·상태 저장, 재시도 |
| `wiki` | 범용 Operation 위키 렌더링과 `SpecificationExtension`·`diagrams` 주입 경계 | 도메인 명세나 위키 원본, Operation 전용 다이어그램의 소유권 |
| `wiki_svg` | `SvgCanvas` 및 정적 `wiki.css` 클래스 기반 범용 SVG 레이아웃 기본 요소 | 특정 Operation의 시스템·기능·워크플로 다이어그램 |

각 Operation은 ExOps 서버, canonical/digest 호출, InterOps 전송, Work 검증·실행 계획, Host Discord 알림 전송 보조, 위키 빌드에 이 라이브러리를 선택적으로 소비할 수 있습니다. Operation별 route·admission·effect 실행·자격 증명·tool 정책·프로필 저장은 소유 Operation에 남고, Sites/Operation 원고·생성된 HTML·Operation 전용 다이어그램은 `Sites/`에 둡니다.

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

## Sites: 개인 tailnet에서만 보기

Sites는 `/` 허브와 `/<operation_id>/`, 필수 `/<operation_id>/wiki/`를 함께 생성하며 원고와 생성 결과는 `Sites/`에 위치합니다. 배포자는 생성 결과와 emitted-file manifest만 서버에 두면 됩니다. `sites.json`, `.git`, `_source`, 저장소 원본은 자동 제공하지 않습니다. 교육용 source 링크는 Sites 빌더가 명시적 `public_sources` 목록으로 만든 escaped HTML 뷰어만 게시합니다.

```sh
python -m operationkit.sites --root ../Sites --port 8766 \
  --allowed-host my-server.example-tailnet.ts.net
# 서버 소유자가 의도적으로 수행하는 별도 배포 명령
# tailscale serve --bg http://127.0.0.1:8766
```

위 명령은 예시이며 라이브러리나 빌드가 Tailscale을 실행하지 않습니다. **Serve의 private-tailnet 접근 제어**가 진입 경계이며 Funnel은 사용하지 않습니다. 프록시의 `Host`를 그대로 전달하는 구성이라면 실제 tailnet authority를 `--allowed-host`로 선택합니다. 로컬 Host도 계속 허용됩니다. 공개 인터넷 배포는 하지 않습니다.

컨테이너를 쓸 때는 내부에서만 `--host 0.0.0.0`을 선택하고 호스트 포트를 `-p 127.0.0.1:8766:8766`으로 게시합니다. 호스트의 모든 인터페이스에 포트를 게시하지 않습니다. 표준 로컬 서빙은 `Sites/`의 `make serve`를 사용합니다.

`ExposurePolicy`는 기본 loopback bind와 명시적 bind 선택, 추가 `allowed_hosts`, `allowed_origins`를 설정합니다. TLS를 종료하는 Serve 뒤에서 Owner API도 쓰려면 실제 `https://...ts.net` Origin을 소유 Operation 설정에 명시합니다. 이 설정은 네트워크 경계 검사일 뿐, 전달 헤더를 사용자 권한이나 effect 승인으로 바꾸지 않습니다. 정적인 wiki의 GET/HEAD에는 Origin 검사를 하지 않습니다.

독립 Sites 서버에는 API route가 없습니다. Owner 앱은 `PublishedSite`와 자신의 `owner_operation_id`를 넘겨 자신의 게시물만 제공하고, action은 자신의 ExOps route에만 연결합니다. 다른 Operation의 효과나 canonical State를 대신 소유하지 않습니다. root manifest의 `operations` 목록에 등록된 각 `/<id>/export-manifest.json`을 시작 시 한 번 읽어 정확한 게시 경로를 합칩니다. 따라서 Operation별 빌드는 자기 manifest만 갱신하며 허브·다른 Operation 파일을 바꾸지 않습니다. 요청마다 root 내부의 일반 파일만 열며 경로 순회·숨김 경로·symlink는 거부합니다. manifest 구성 변경은 서버 재시작으로 반영합니다.
