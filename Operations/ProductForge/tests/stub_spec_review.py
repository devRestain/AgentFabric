"""Scripted final-review results for Cycle workflow and fake-pane fixtures."""
import json


def review_data(prompt):
    return json.loads(prompt.split("## Task data\n```json\n", 1)[1].split("\n```", 1)[0])


def final_pass(digest, *, data=None, cwd=None, base_commit=""):
    packet = {"digest": digest, "verdict": "pass", "summary": "최종 검토를 마쳤습니다.",
              "directions": [], "findings": [], "items": []}
    if data is None:
        return {**packet, "base_commit": base_commit, "changed_nodes": []}
    if data["items"]:
        req = max(path.stem for path in cwd.glob("**/REQ-*.md") if path.parent.name in ("changed", "nodes"))
        packet["items"] = [{"id": item["id"], "status": "met", "evidence": [req], "note": "검증 기준을 확인했습니다."}
                           for item in data["items"]]
    return packet
