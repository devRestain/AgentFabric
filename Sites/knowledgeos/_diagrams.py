"""Inline SVG diagrams owned by the KnowledgeOS publication."""

from __future__ import annotations

from collections.abc import Callable

from operationkit.wiki_svg import SvgCanvas


# ---------------------------------------------------------------------------
# system-map
# ---------------------------------------------------------------------------
def _system_map(data: dict) -> str:
    s = SvgCanvas("system-map", 960, 450, "KnowledgeOS 시스템 구성도: 표면, Owner, 실행 엔진, 저장소, 외부 서비스")
    s.lane(10, 8, 940, 104, "표면 · 요청은 모두 Owner로 들어간다")
    surfaces = [
        (30, ["Thin Client", "Obsidian 명령 · 사이드바"], "d-box-accent"),
        (270, ["브라우저 콘솔", "관찰 · 관리"], "d-box"),
        (510, ["CLI", "유지보수 · 설치"], "d-box"),
        (750, ["다른 Operation", "Gateway 제출 · 질의"], "d-box-muted"),
    ]
    centers = []
    for x, lines, cls in surfaces:
        s.box(x, 38, 190, 58, lines, cls)
        centers.append(x + 95)
    for cx in centers:
        s.edge([(cx, 96), (cx, 126)], arrow=False)
    s.edge([(centers[0], 126), (centers[-1], 126)], arrow=False)
    s.edge([(480, 126), (480, 150)])

    s.box(
        290,
        150,
        380,
        270,
        [
            "Owner / ExOps",
            "Director 승인 (정형=정적, 자유 텍스트=모델)",
            "정책 확인 · 입력 스냅샷 · 제출 검증",
            "Vault 쓰기 · 영수증 · 스케줄러",
            "단일 권한자: 역할은 파일·셸·네트워크 없음",
        ],
        "d-box-accent",
        fit=False,
    )
    # left column: storage
    left = [
        (150, ["Vault", "사용자 정본 · Owner만 기록"], "d-box-ok"),
        (225, ["State", "요청·Work 기록 · 벡터 색인"], "d-box"),
        (300, ["HermesTrace", "Experience 후보 (InterOps)"], "d-box-muted"),
    ]
    for y, lines, cls in left:
        s.box(30, y, 220, 56, lines, cls)
    s.edge([(290, 178), (250, 178)], arrow=True)
    s.edge([(290, 253), (250, 253)], arrow=True)
    s.edge([(290, 328), (250, 328)], dashed=True, arrow=True)
    # right column: execution and services
    right = [
        (150, ["Temporal + LangGraph", "Work 실행 · 그래프"], "d-box"),
        (225, ["Hermes 역할 프로필", "모델 역할마다 1개"], "d-box"),
        (300, ["Ollama", "로컬 임베딩 (loopback)"], "d-box-muted"),
        (375, ["kos-ops → Discord", "송신 전용 알림"], "d-box-muted"),
    ]
    for y, lines, cls in right:
        s.box(710, y, 220, 56, lines, cls)
        s.edge([(670, y + 28), (710, y + 28)], arrow=True)
    s.label(480, 442, "실선: 호출 · 기록   점선: 후보·알림 같은 단방향 전달", cls="d-label-small")
    return s.render()


# ---------------------------------------------------------------------------
# review-flow
# ---------------------------------------------------------------------------
def _review_flow(data: dict) -> str:
    s = SvgCanvas("review-flow", 960, 410, "검토 흐름: 제안의 적용·거절, preimage SHA 확인, applied·stale·unknown 결과")
    H = 58
    # edges
    s.edge([(150, 200), (180, 200)])
    s.edge([(310, 200), (340, 200)])
    s.label(325, 190, "적용")
    s.edge([(245, 171), (245, 55), (340, 55)])
    s.label(252, 112, "거절", anchor="start")
    s.edge([(490, 55), (520, 55)])
    s.edge([(490, 200), (520, 200)])
    s.edge([(595, 171), (595, 110), (720, 110)])
    s.label(603, 140, "일치", anchor="start")
    s.edge([(670, 200), (720, 200)])
    s.label(695, 190, "불일치")
    s.edge([(415, 229), (415, 300), (720, 300)], dashed=True)
    s.label(560, 292, "응답 유실 · 결과 미확정")

    s.box(10, 171, 140, H, ["제안 노트", "type: proposal"], "d-box-muted")
    s.box(180, 171, 130, H, ["사용자 결정", "적용 · 거절"], "d-box-accent")
    s.box(340, 26, 150, 58, ["결정 기록", "거절"], "d-box")
    s.box(520, 26, 150, 58, ["제안 파일 삭제", "대상 노트 불변"], "d-box-muted")
    s.box(340, 171, 150, H, ["결정 먼저 기록", "받음 → 적용 시도"], "d-box")
    s.box(520, 171, 150, H, ["SHA-256 확인", "대상 = preimage?"], "d-box-accent")
    s.box(720, 75, 220, 70, ["applied", "체크한 변경만 적용", "제안 파일 삭제"], "d-box-ok")
    s.box(720, 165, 220, 70, ["accepted-not-applied", "대상 변경 없음 · 제안 stale", "재요청 안내 · 7일 후 삭제"], "d-box-warn")
    s.box(720, 270, 220, 60, ["unknown", "요청 ID의 기록된 결과 조회"], "d-box-muted")
    s.label(830, 348, "재전송하지 않는다", cls="d-label-small")

    s.lane(10, 360, 940, 44)
    s.parts.append(
        s.text(
            480,
            382,
            [("d-label-small", "되돌리기: 대상이 마지막 자동 변경 결과와 같을 때만 preimage 복원 · 아니면 거절하고 Git 이력 안내")],
        )
    )
    return s.render()


# ---------------------------------------------------------------------------
# semantic-pipeline
# ---------------------------------------------------------------------------
def _semantic_pipeline(data: dict) -> str:
    s = SvgCanvas("semantic-pipeline", 960, 350, "의미 색인 파이프라인: 대상 노트, 청크, Ollama 임베딩, State 벡터, 검색과 관련 노트")
    s.lane(10, 10, 740, 38)
    s.parts.append(
        s.text(380, 29, [("d-label-small", "트리거: embed 작업(매시 :30) 또는 knowledgeos index embed → 정적 EmbeddingOfficer Work")])
    )
    s.edge([(90, 48), (90, 70)])
    y, h = 70, 100
    cols = [
        (20, 160, ["자격 있는 노트", "approve만", "보고서도 포함", "전송 직전 재확인"], "d-box-accent"),
        (210, 160, ["청크 분할", "제목+본문 약 1,500자", "헤딩·문단 경계", "frontmatter 제외"], "d-box"),
        (400, 160, ["Ollama 임베딩", "loopback HTTP만", "qwen3-embedding", "원격 모델 없음"], "d-box-muted"),
        (590, 160, ["State 벡터 색인", "State/semantic/", "파생 데이터", "Vault·Git에 없음"], "d-box"),
    ]
    for x, w, lines, cls in cols:
        s.box(x, y, w, h, lines, cls)
    for x1, x2 in ((180, 210), (370, 400), (560, 590)):
        s.edge([(x1, 120), (x2, 120)])
    s.edge([(750, 120), (780, 89)])
    s.edge([(750, 120), (780, 151)])
    s.box(780, 62, 170, 54, ["관련 노트", "이웃 5개 · 점수 0.5↑"], "d-box-ok")
    s.box(780, 124, 170, 54, ["의미 검색", "질문만 임베딩"], "d-box-ok")

    s.box(
        20,
        215,
        300,
        100,
        ["임베딩 제외", "deny · 99_System/", "제안(proposal) · 충돌 마커 노트", "제외된 노트는 벡터도 삭제"],
        "d-box-bad",
    )
    s.edge([(170, 215), (170, 170)], dashed=True)
    s.box(
        340,
        215,
        280,
        100,
        ["증분 갱신", "내용 SHA-256이 다르거나", "벡터가 없는 노트만 처리", "삭제·이름 변경도 정리"],
        "d-box",
    )
    s.edge([(480, 215), (480, 170)], dashed=True)
    s.box(
        640,
        215,
        310,
        100,
        ["실패와 준비 상태", "Ollama 불가: Work 실패", "기존 벡터는 유지", "벡터 없으면 의미 검색 unavailable"],
        "d-box-warn",
    )
    s.edge([(795, 215), (795, 178)], dashed=True)
    s.label(480, 338, "키워드 검색은 Obsidian 핵심 검색이 맡고 인덱스 없이 동작한다")
    return s.render()


DIAGRAMS: dict[str, Callable[[dict], str]] = {
    "system-map": _system_map,
    "review-flow": _review_flow,
    "semantic-pipeline": _semantic_pipeline,
}
