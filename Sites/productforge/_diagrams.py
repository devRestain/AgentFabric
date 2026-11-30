"""Inline SVG diagrams owned by the ProductForge publication."""

from __future__ import annotations

from collections.abc import Callable

from operationkit.wiki_svg import SvgCanvas


# ---------------------------------------------------------------------------
# mode-flow
# ---------------------------------------------------------------------------
def _mode_flow(data: dict) -> str:
    s = SvgCanvas(
        "mode-flow",
        960,
        430,
        "ProductForge 모드와 변경 경로 흐름: INTERVIEW, STEER, SPEC, PENDING, APPROVED, BUILD 상태 전환과 승인된 명세 위의 변경 경로(Lane 0~3) 분류",
    )
    # Top lane: main mode progression
    s.lane(10, 8, 940, 210, "명세 저장소와 PR 상태로 파생되는 모드 흐름")

    # Row 1: main pipeline (INTERVIEW -> SPEC -> PENDING -> APPROVED -> BUILD)
    s.box(25, 42, 148, 66, ["INTERVIEW", "차단 질문 해결", "Opus 대화 → ADR"], "d-box-warn")
    s.box(205, 42, 175, 66, ["SPEC", "명세 라운드·거시 검토", "제출 검사 → 명세 PR"], "d-box-accent")
    s.box(412, 42, 148, 66, ["PENDING", "명세 PR 미승인", "실행 없이 대기"], "d-box-muted")
    s.box(597, 42, 148, 66, ["APPROVED", "사람 승인·병합", "구현 요청 대기"], "d-box-ok")
    s.box(782, 42, 152, 66, ["BUILD", "구현 구간 실행", "검증·구현 PR"], "d-box-accent")

    # Forward edges between main modes
    s.edge([(173, 75), (205, 75)])
    s.edge([(380, 75), (412, 75)])
    s.edge([(560, 75), (597, 75)])
    s.edge([(745, 75), (782, 75)])
    s.label(763, 66, "요청")

    # STEER box below SPEC
    s.box(205, 142, 175, 60, ["STEER", "L0·L1 완료 후 방향", "Opus 대화 → S-n"], "d-box")
    s.edge([(265, 108), (265, 142)])
    s.label(258, 128, "L0·L1 완료", anchor="end")
    s.edge([(320, 142), (320, 108)])
    s.label(327, 128, "방향 기록", anchor="start")

    # Return edges to INTERVIEW (needs_human from SPEC, needs_spec from BUILD)
    s.edge([(205, 94), (188, 94), (188, 168), (99, 168), (99, 108)], dashed=True)
    s.label(144, 160, "질문 발생")

    s.edge([(858, 108), (858, 200), (60, 200), (60, 108)], dashed=True)
    s.label(530, 193, "구현 중 명세 결함(needs_spec) → 질문 기록 후 INTERVIEW 복귀")

    # Bottom lane: lane intake on an approved spec
    s.lane(10, 234, 940, 166, "승인된 명세(APPROVED) 위 새 요청의 변경 경로 분류 (System 1 Jev + 코드 진리표 → 사용자 확인)")

    s.box(20, 278, 166, 76, ["새 요청 접수", "System 1 질문 4건", "미확정 시 큰 경로", "사용자 1줄 확인"], "d-box-accent")

    lanes = [
        (210, ["Lane 0 · 불변", "버그 수정·리팩터", "바로 BUILD 진입"], "d-box-ok"),
        (395, ["Lane 1 · 소규모", "CR 작성·검토 각 1회", "승인 후 BUILD"], "d-box"),
        (580, ["Lane 2 · 기능 추가", "해당 절 L1~L2·검토", "승인 후 BUILD"], "d-box"),
        (765, ["Lane 3 · 신규·개편", "L0~L2·STEER 전체", "승인 후 BUILD"], "d-box-warn"),
    ]
    for x, lines, cls in lanes:
        s.box(x, 278, 172, 76, lines, cls)

    # Fan-out edges from intake to lanes 0..3
    s.edge([(186, 316), (210, 316)])
    s.edge([(103, 354), (103, 376), (851, 376)], arrow=False)
    for cx in (481, 666, 851):
        s.edge([(cx, 376), (cx, 354)])

    # Dashed connector from APPROVED down to lane intake
    s.edge([(671, 108), (671, 224), (103, 224), (103, 278)], dashed=True)
    s.label(480, 418, "모드는 대화가 아니라 Vaults/Specs 파일과 PR 상태에서 계산한다 · 모든 명세 변경은 사람 GitHub 승인이 필요하다")
    return s.render()


# ---------------------------------------------------------------------------
# spec-round
# ---------------------------------------------------------------------------
def _spec_round(data: dict) -> str:
    s = SvgCanvas(
        "spec-round",
        960,
        360,
        "명세 라운드(spec_round) 그래프: draft, find_issues, revise, review 단계와 통과·재시도·한도 도달·질문 분기",
    )
    s.lane(10, 8, 940, 218, "spec_round 그래프 (Temporal Workflow + LangGraph · 라운드 기본 한도 2회)")

    # Main 4 provider nodes
    y, h = 62, 74
    s.box(25, y, 150, h, ["1. draft", "Neon (agy)", "초안 작성·커밋"], "d-box-accent")
    s.box(205, y, 155, h, ["2. find_issues", "Codex", "모순·누락·검증성"], "d-box")
    s.box(390, y, 150, h, ["3. revise", "Neon (agy)", "이슈 반영·커밋"], "d-box")
    s.box(570, y, 150, h, ["4. review", "Sonnet 5.5", "라운드 결과 판정"], "d-box-accent")

    s.edge([(175, 99), (205, 99)])
    s.edge([(360, 99), (390, 99)])
    s.edge([(540, 99), (570, 99)])

    # Retry loop: review fail with remaining budget -> next_round -> find_issues
    s.edge([(645, 136), (645, 198), (282, 198), (282, 136)])
    s.label(463, 189, "보완 필요(fail) · 잔여 라운드 있음 → 다음 라운드(find_issues부터 3단계)")

    # Terminal outcomes on the right
    s.box(770, 28, 170, 52, ["ready", "통과 · 다음 단계"], "d-box-ok")
    s.box(770, 98, 170, 52, ["budget_exhausted", "한도 도달 · 확인"], "d-box-warn")

    s.edge([(720, 80), (770, 54)])
    s.label(742, 54, "통과", anchor="end")
    s.edge([(720, 118), (770, 124)])
    s.label(744, 138, "한도")

    # needs_human path at bottom
    s.lane(10, 242, 940, 90, "중간 중단 경로 · 어느 단계에서든 차단 질문이 생기면 즉시 종료")
    s.box(330, 266, 300, 54, ["needs_human", "질문 파일 기록 → INTERVIEW 모드"], "d-box-warn")

    # Dashed drops from any of the 4 nodes to needs_human
    for cx in (100, 282, 465, 645):
        s.edge([(cx, 136), (cx, 250)], dashed=True, arrow=False)
    s.edge([(100, 250), (645, 250)], dashed=True, arrow=False)
    s.edge([(480, 250), (480, 266)], dashed=True)

    s.label(480, 348, "종료 시 levels/L<n>.md를 커밋한다 · L2가 ready이면 거시 검토(Opus)와 제출 조건 검사로 이어진다")
    return s.render()


# ---------------------------------------------------------------------------
# build-segment
# ---------------------------------------------------------------------------
def _build_segment(data: dict) -> str:
    s = SvgCanvas(
        "build-segment",
        960,
        430,
        "구현 구간(build_segment) 그래프: prepare, workers, integrate, checks, 작업별 검토, 거시 검토(단일 작업 시 생략), 인수 기준 평가와 종료 분기",
    )
    s.lane(10, 8, 940, 268, "build_segment 그래프 (DispatchPlan 기반 · 다중 작업 6단계 / 단일 작업 5단계)")

    # Row 1: prepare -> workers -> integrate -> checks
    y1, h1 = 44, 68
    s.box(25, y1, 185, h1, ["1. prepare", "계획·대상·AC 검증", "Specs@sha·기준 커밋"], "d-box-accent")
    s.box(245, y1, 205, h1, ["2. workers", "pi-worker-* 병렬 실행", "작업 worktree·범위 검사"], "d-box")
    s.box(485, y1, 210, h1, ["3. integrate", "의존 순서 --no-ff 병합", "충돌 시 pi-worker-medium"], "d-box")
    s.box(730, y1, 205, h1, ["4. checks", "작업·계획 점검 명령", "통합 worktree·120초 제한"], "d-box")

    s.edge([(210, 78), (245, 78)])
    s.edge([(450, 78), (485, 78)])
    s.edge([(695, 78), (730, 78)])

    # Turn down from checks to Row 2
    s.edge([(832, 112), (832, 134), (125, 134), (125, 158)])

    # Row 2: per-task review -> macro review (optional) -> acceptance evaluation
    y2, h2 = 158, 76
    s.box(25, y2, 200, h2, ["5. 작업별 검토", "Sonnet 5.5 (작업마다)", "diff·점검·범위 확인"], "d-box")
    s.box(295, y2, 225, h2, ["6. 거시 검토 (선택)", "Opus 5.5 · 통합 diff", "작업이 1개면 생략"], "d-box-muted")
    s.box(590, y2, 345, h2, ["7. 인수 기준 평가 (eval)", "명령 실행(코드) → System 1(Jev) 판정", "미확정(0.3~0.7)·관찰 항목은 Sonnet 보완"], "d-box-accent")

    s.edge([(225, 196), (295, 196)])
    s.label(260, 188, "2개 이상")
    s.edge([(520, 196), (590, 196)])

    # Skip arrow for single task: review -> eval
    s.edge([(125, 234), (125, 260), (762, 260), (762, 234)], dashed=True)
    s.label(445, 253, "단일 작업(Lane 0 등)은 거시 검토를 건너뛰고 바로 평가로 이동")

    # Bottom lane: terminal routes
    s.lane(10, 290, 940, 112, "종료 판정 (route) · 워크플로는 push나 PR을 직접 열지 않고 결과를 Manager에 돌려준다")

    s.box(35, 322, 270, 66, ["pass", "통합·점검·검토·AC 모두 충족", "Manager가 Specs@sha 인용 PR 진행"], "d-box-ok")
    s.box(345, 322, 270, 66, ["remaining_work", "미충족·지적·충돌 남음", "통합 결과 보존 후 다음 구간 계획"], "d-box-warn")
    s.box(655, 322, 270, 66, ["needs_spec", "명세 결함·모순 발견", "질문 기록 후 INTERVIEW 복귀"], "d-box-bad")

    # Routing edges from eval to outcomes
    s.edge([(762, 276), (762, 306)], arrow=False)
    s.edge([(170, 306), (790, 306)], arrow=False)
    s.edge([(170, 306), (170, 322)])
    s.edge([(480, 306), (480, 322)])
    s.edge([(790, 306), (790, 322)])

    s.label(480, 418, "workers · integrate · 작업별 검토 · 거시 검토 · eval 어디서든 명세 질문이 생기면 needs_spec으로 종료한다")
    return s.render()


DIAGRAMS: dict[str, Callable[[dict], str]] = {
    "mode-flow": _mode_flow,
    "spec-round": _spec_round,
    "build-segment": _build_segment,
}
