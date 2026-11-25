# OperationKit

OperationKit은 AgentFabric 환경을 구성하는 **상위 공급자 계층**이자, 하위 Operation들이 선택해서 소비하는 작고 정적인 Python 공통 라이브러리입니다. 정적인 Core의 일부가 아니며, 별도 데몬·상태 저장소·사용자 계정·로그인 화면·전용 컨테이너 이미지를 만들지 않습니다. Python 3.12 이상에서 실행되며 런타임과 검증 모두 표준 라이브러리만 사용합니다. 패키지 빌드 메타데이터에만 Hatchling을 선언합니다.

## 내용과 책임

| 모듈 | 제공하는 것 | 제공하지 않는 것 |
| --- | --- | --- |
| `canonical` | Operation 공통 canonical JSON, SHA-256 | 새 상태나 다른 해시 규약 |
| `exops` | Req, Router, 로컬 HTTP 서버, Host/Origin·JSON 경계 | 요청을 승인하거나 다른 Owner의 효과를 실행하는 권한 |
| `sites` | 생성된 `export-manifest.json`에 명시된 파일만 GET/HEAD 제공 | 디렉터리 목록, 소스 원본 전체 공개, State·자격 증명 제공 |
| `interops` | 크기 제한·HMAC 프레이밍, 단일 Unix socket 교환, 명시적 발신자 grant 검사 | 재시도, 영수증 저장, Experience 구현 |
| `hermes` | 순수 profile/settings/model route 검증·매핑 | provider 호출, 계정 설정, 설치, ACP 프로세스·세션 |
| `wiki` | 범용 Operation 위키 렌더링과 `SpecificationExtension`·`diagrams` 주입 경계 | 도메인 명세나 위키 원본, 하위 Operation 전용 다이어그램의 소유권 |
| `wiki_svg` | `SvgCanvas` 및 정적 `wiki.css` 클래스 기반 범용 SVG 레이아웃 기본 요소 | 특정 Operation의 시스템·기능·워크플로 다이어그램 |

하위 Operation은 ExOps 서버, canonical/digest 호출, InterOps 전송, Hermes profile 생성, 위키 빌드에 이 패키지를 선택적으로 소비할 수 있습니다. Operation별 route·admission·tool 정책·프로필 저장·전용 다이어그램은 해당 Operation 또는 형제 Sites 저장소에 남습니다.

## 설치와 검증

OperationKit은 하위 Operation이나 특정 Docker 이미지 없이 독립적으로 검증됩니다.

```sh
# Python 3.12+ 표준 라이브러리(unittest)만으로 전체 검증
make test

# 특정 테스트 파일만 실행
make test TESTS='tests/test_exops.py tests/test_sites.py tests/test_interops.py tests/test_hermes.py'

# 다른 Python 인터프리터 지정
make test PYTHON=python3.12
```

하위 Operation은 `pyproject.toml` 등에서 이 저장소를 로컬 패키지 의존성으로 참조해 설치할 수 있으며, OperationKit은 어떤 하위 Operation에도 역의존하지 않습니다.

## Sites: 개인 tailnet에서만 보기

Sites는 `/` 허브와 `/<operation_id>/`, 필수 `/<operation_id>/wiki/`를 함께 생성합니다. 배포자는 생성 결과와 emitted-file manifest만 서버에 두면 됩니다. `sites.json`, `.git`, `_source`, workspace 원본은 자동 제공하지 않습니다. 교육용 source 링크는 Sites 빌더가 명시적 `public_sources` 목록으로 만든 escaped HTML 뷰어만 게시합니다.

```sh
python -m operationkit.sites --root ../Sites --port 8766 \
  --allowed-host my-server.example-tailnet.ts.net
# 서버 소유자가 의도적으로 수행하는 별도 배포 명령
# tailscale serve --bg http://127.0.0.1:8766
```

위 명령은 예시이며 라이브러리나 빌드가 Tailscale을 실행하지 않습니다. **Serve의 private-tailnet 접근 제어**가 진입 경계이며 Funnel은 사용하지 않습니다. 프록시의 `Host`를 그대로 전달하는 구성이라면 실제 tailnet authority를 `--allowed-host`로 선택합니다. 로컬 Host도 계속 허용됩니다. 공개 인터넷 배포는 하지 않습니다.

컨테이너는 내부에서만 `--host 0.0.0.0`을 선택하고 호스트 포트를 `-p 127.0.0.1:8766:8766`으로 게시합니다. 호스트의 모든 인터페이스에 포트를 게시하지 않습니다. 유지되는 컨테이너 명령은 Sites의 `make serve`를 사용합니다.

`ExposurePolicy`는 기본 loopback bind와 명시적 bind 선택, 추가 `allowed_hosts`, `allowed_origins`를 설정합니다. TLS를 종료하는 Serve 뒤에서 Owner API도 쓰려면 실제 `https://...ts.net` Origin을 소유 Operation 설정에 명시합니다. 이 설정은 네트워크 경계 검사일 뿐, 전달 헤더를 사용자 권한이나 effect 승인으로 바꾸지 않습니다. 정적인 wiki의 GET/HEAD에는 Origin 검사를 하지 않습니다.

독립 Sites 서버에는 API route가 없습니다. Owner 앱은 `PublishedSite`와 자신의 `owner_operation_id`를 넘겨 자신의 게시물만 제공하고, action은 자신의 ExOps route에만 연결합니다. 다른 Operation의 효과나 canonical State를 대신 소유하지 않습니다. root manifest의 `operations` 목록에 등록된 각 `/<id>/export-manifest.json`을 시작 시 한 번 읽어 정확한 게시 경로를 합칩니다. 따라서 Operation별 worktree 빌드는 자기 manifest만 갱신하며 허브·다른 Operation 파일을 바꾸지 않습니다. 요청마다 root 내부의 일반 파일만 열며 경로 순회·숨김 경로·symlink는 거부합니다. manifest 구성 변경은 서버 재시작으로 반영합니다.
