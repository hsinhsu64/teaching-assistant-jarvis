"""病例討論的一次提問：發出、結束，以及投影和主持人各自看得到的內容。學員口頭回答，程式不收回覆。

- display（投影）：不含還沒投影的追問與參考重點
- host（主持人）：全部
呼叫端持有 state.lock。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from .case_points import STAGES, CasePoint, phi_labels

PHI_SKIPPED = "已略過：疑似識別資訊"


class CaseSession:
    def __init__(self, point: CasePoint, deck_name: str, number: int, total: int):
        self.id = uuid.uuid4().hex
        self.point = point
        self.deck_name = deck_name
        self.number, self.total = number, total
        self.status: Literal["open", "ended"] = "open"
        self.asked_at = datetime.now()
        self.ended_at: datetime | None = None
        self.shown: list[str] = []       # 投影中的追問
        self.projected: list[str] = []   # 投影過的追問（寫進紀錄）
        self.points_shown = False        # 參考重點投影中；一次全部
        self.points_projected = False    # 投影過（寫進紀錄）
        self.lookups: list[dict] = []    # 這次提問中查過的文獻問題 {question, citations}

    def end(self) -> None:
        if self.status != "ended":
            self.status = "ended"
            self.ended_at = datetime.now()

    # ---- 視圖 ----

    def view_for_display(self) -> dict:
        return {"id": self.id, "status": self.status, "number": self.number, "total": self.total,
                "stage_label": STAGES[self.point.stage], "question": self.point.question,
                "followups": list(self.shown),
                "points": [k.text for k in self.point.key_points] if self.points_shown else []}

    def view_for_host(self) -> dict:
        return self.view_for_display() | {
            "page": self.point.page, "stage": self.point.stage,
            "key_points": self.point.to_dict()["key_points"], "points_shown": self.points_shown,
            "preset": list(self.point.followups)}

    # ---- 紀錄 ----

    def record(self) -> dict:
        """寫進紀錄的內容。"""
        def safe(text: str) -> str:
            return PHI_SKIPPED if phi_labels(text) else text

        def when(t: datetime | None) -> str:
            return t.isoformat(timespec="seconds") if t else ""

        return {
            "deck": self.deck_name, "page": self.point.page, "stage": STAGES[self.point.stage],
            "question": self.point.question,
            "asked_at": when(self.asked_at), "ended_at": when(self.ended_at),
            "followups": [safe(t) for t in self.projected],
            "key_points": [safe(k.text) for k in self.point.key_points] if self.points_projected else [],
            "lookups": [{**x, "question": safe(x["question"])} for x in self.lookups],
        }
