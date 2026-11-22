# OperationKit

Operation이 선택해서 사용하는 작은 Python 공통 라이브러리입니다. 정적인 Core의 일부가 아니며, 별도 데몬·상태 저장소·사용자 계정·로그인 화면을 만들지 않습니다. Python 3.12 이상에서 실행되며 런타임 외부 의존성이 없습니다. 패키지 빌드에만 Hatchling을 사용합니다.

## 내용과 책임

| 모듈 | 제공하는 것 | 제공하지 않는 것 |
| --- | --- | --- |
| `canonical` | 기존 Operation과 동일한 canonical JSON, SHA-256 | 새 상태나 다른 해시 규약 |
| `exops` | Req, Router, 로컬 HTTP 서버, Host/Origin·JSON 경계 | 요청을 승인하거나 다른 Owner의 효과를 실행하는 권한 |
| `sites` | 생성된 `export-manifest.json`에 명시된 파일만 GET/HEAD 제공 | 디렉터리 목록, 소스 원본 전체 공개, State·자격 증명 제공 |
| `interops` | 크기 제한·HMAC 프레이밍, 단일 Unix socket 교환, 명시적 발신자 grant 검사 | 재시도, 영수증 저장, Experience 구현 |
| `hermes` | 순수 profile/settings/model route 검증·매핑 | provider 호출, 계정 설정, 설치, ACP 프로세스·세션 |
| `wiki` | Operation 위키 렌더링과 공통 시각 자료 | 도메인 명세나 위키 원본의 소유권 |

KnowledgeOS는 이 패키지를 실제 ExOps 서버, canonical/digest 호출, InterOps 전송, Hermes profile 생성에서 사용합니다. Operation별 route·admission·tool 정책·프로필 저장은 KnowledgeOS에 남습니다. HermesTrace/Experience backend의 구현이나 마이그레이션은 이 변경의 범위가 아닙니다.

## 설치와 개발

KnowledgeOS의 `pyproject.toml`은 `../../OperationKit`을 명시적인 로컬 패키지 의존성으로 선언합니다. 실제 실행 환경도 두 저장소를 같은 형제 배치로 두고 **KnowledgeOS 환경에서 `uv sync --frozen`으로 함께 설치**해야 합니다. 테스트의 `PYTHONPATH`만 맞추는 것으로 런타임 설치를 대신하지 않습니다. 기존 실행 중인 환경은 자동으로 바꾸지 않습니다.

```sh
# 이미 준비된 Python 3.12.8 / uv 0.8.14 개발 이미지 사용
make test
# 범위를 줄일 때
make test TESTS='tests/test_exops.py tests/test_sites.py tests/test_interops.py tests/test_hermes.py'
```

이미지 이름은 `agentfabric-knowledgeos-dev:py3.12.8-uv0.8.14`이며, `KNOWLEDGEOS_DEV_IMAGE`으로 같은 도구 체인의 고정 이미지 digest를 지정할 수 있습니다. 의존성 잠금 갱신과 이미지 재빌드는 KnowledgeOS의 `make lock`, `make image-build`가 담당합니다. 빌드는 KnowledgeOS의 Dockerfile·패키지 선언·lock과 선택한 OperationKit checkout의 패키지 선언·Python 모듈·위키 CSS/JS만 임시 context에 복사해 tar/stdin으로 전달합니다. buildx나 새 호스트 도구는 필요하지 않으며 workspace 전체나 Git·가상환경·State·Runtime을 이미지 빌드에 보내지 않습니다.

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
