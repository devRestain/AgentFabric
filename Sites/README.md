# AgentFabric Sites

AgentFabric의 레거시 정적 게시물입니다. `/`는 기존 게시물 목록, `/architecture.html`은 마지막 전체 빌드 시점의 정적 구조 지도입니다. `/<operation_id>/`에서는 기존 소개와 위키를 읽을 수 있습니다. 이 사이트는 실행 대시보드가 아닙니다.

`knowledgeos`와 `productforge`는 게시 시점의 자료로 동결되었습니다. 허브에 **레거시 자료 — 갱신 중단, 추후 조정 예정**으로 표시되며, 승인된 재생성 시 각 소개 페이지에도 같은 문구를 표시합니다. Operation에 위키 유지 의무는 없으며, Core로 새 Operation을 생성해도 Sites 네임스페이스나 등록 항목은 생기지 않습니다.

## 생성과 검사

호스트 Python 3.12+와 `OperationKit/src`만 사용합니다.

- `make -C Sites build`: 허브(구조 지도 포함)와 동결되지 않은 네임스페이스를 생성합니다. `OPERATION=<id>`를 지정하면 해당 네임스페이스만 생성하며, 동결된 ID의 게시물은 변경하지 않습니다.
- `make -C Sites check`: 허브와 각 네임스페이스의 게시 manifest, SHA-256, 링크, 로컬 리소스를 검사합니다. `OPERATION=<id>`를 지정하면 해당 네임스페이스만 검사합니다. 재생성 결과와 비교하는 대상은 동결되지 않은 네임스페이스뿐입니다. 허브 구조 지도는 현재 저장소 구조와 비교하지 않습니다.
- `make -C Sites test`: 생성기와 정적 제공을 테스트합니다.

소유자가 **한 번의 재생성을 명시적으로 승인한 경우에만** 저장소 루트에서 다음을 실행합니다. 재생성 후에도 `sites.json`의 `frozen` 등록은 유지됩니다.

```sh
PYTHONPATH=OperationKit/src:Sites python3 -B Sites/build_sites.py --operation <id> --refreeze
make -C Sites check OPERATION=<id>
```

`sites.json`은 기존 ID와 동결 목록을 관리합니다. 각 `<id>/`의 `site.json`과 `_source/`는 게시 입력이고, `index.html`, `wiki/`, `source/`, `export-manifest.json`은 생성 결과입니다. 공개 근거는 명시적으로 선별한 파일의 텍스트 사본이며, State·Vault·자격 증명은 제공하지 않습니다. 작업 절차는 [sites-publish](.agents/skills/sites-publish/SKILL.md)에 있습니다.

## 열람

`make -C Sites serve`는 루프백(`127.0.0.1`)에서 manifest에 등록된 파일만 제공합니다. 비공개 tailnet 공유는 소유자가 대상 호스트를 지정하고 별도로 승인해야 합니다. Funnel·공개 인터넷 배포·Operation 자동 기동은 하지 않습니다. 게시 manifest가 바뀌면 정적 Sites 서버만 재시작합니다.
