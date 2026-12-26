# Sites

AgentFabric의 정적 프런트엔드입니다. `/`에서 준비된 페이지를 열고, 각 Operation의 화면은 `/<operation_id>/` 아래에 둡니다. 데이터와 결정은 해당 Operation의 API를 통해서만 다룹니다.

```sh
make -C Sites check
make -C Sites serve PORT=<preview-port>
```

호스트 Python 3.12+만 필요합니다. 로컬 미리보기와 소유자 승인 후의 비공개 tailnet 공개 절차는 [sites-publish](.agents/skills/sites-publish/SKILL.md)를 참고하세요.
