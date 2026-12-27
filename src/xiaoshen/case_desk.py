"""病例討論的主持人工作台：開關、提問草稿、核准。所有和 AppState 的互動都在這裡，共用 state.lock。

預設關閉，只存在記憶體；關閉時不載入提問，投影看不到任何東西。
核准是一次換掉整份：草稿就是下一份的全部內容，所以有核准過的提問時，新增會先把它們帶進草稿。
"""

from __future__ import annotations

import copy
import uuid
from datetime import datetime

from . import eventlog
from .answering import LITERATURE_ROUTES
from .case_points import (MAX_FOLLOWUP, STAGES, CasePoint, KeyPoint, check_points, leak_warnings, load_points,
                          page_print, phi_labels, save_points, store_path)
from .case_session import CaseSession
from .records import save_case_record


class CaseDesk:
    def __init__(self, state):
        self.state = state
        self.enabled = False
        self.points: list[CasePoint] = []  # 核准過、這份簡報可以用的提問
        self.drafts: list[CasePoint] = []
        self.notes: list[str] = []         # 建議提問時的說明（只給主持人看）
        self.job: dict | None = None       # 建議提問的背景工作 {id, started_at}
        self._deck_name = ""
        self.session: CaseSession | None = None  # 進行中（或剛結束）的提問
        self.notice = ""                         # 只給主持人看的一句提示；主持人下一次操作時清掉

    # ---- 開關與換簡報 ----

    def set_enabled(self, on: bool) -> None:
        if not on:
            self.end()
        with self.state.lock:
            self.enabled = on
            if not on:
                self.points, self.job, self.session = [], None, None
        if on:
            self._load()
        self.state._changed()

    def on_deck_changed(self) -> None:
        """打開或重新載入簡報之後（AppState 呼叫）。同一份重新載入時保留草稿。"""
        deck = self.state.answer_deck
        name = deck.name if deck else ""
        if name != self._deck_name:
            self.end()  # 改開另一份簡報；同一份重新載入時，進行中的提問照原內容繼續
        with self.state.lock:
            stopped, self.points, self.job = self.job, [], None
            if name != self._deck_name:
                self.drafts, self.notes = [], []
            elif stopped:
                self.notes = ["簡報剛更新過，請再按一次建議提問"]
            self._deck_name = name
        if self.enabled:
            self._load()

    def _load(self) -> None:
        """載入這份簡報核准過的提問，並重新檢查草稿。讀檔與抽字放在鎖外，不擋翻頁。"""
        st = self.state
        deck = st.answer_deck
        if deck is None:
            return
        path = store_path(st.config.folder("題庫"), deck.name)
        plain = [deck.page_text(i) for i in range(deck.page_count)] if path.exists() else []
        points, warning = load_points(path, deck.name, deck.content_hash, plain)
        texts = st.deck_texts() if self.drafts else []
        with st.lock:
            if st.answer_deck is not deck or not self.enabled:
                return
            self.points = points
            for p in self.drafts:
                p.warnings = leak_warnings(p, texts, deck.name)
            if warning:
                st.warnings.append(warning)

    def _need_on(self) -> None:
        if not self.enabled:
            raise RuntimeError("病例討論沒有打開")

    # ---- 草稿 ----

    def put_drafts(self, points: list[CasePoint], notes: list[str]) -> None:
        """換上一批草稿（建議提問的結果），已核准的不動。"""
        self._need_on()
        texts = self.state.deck_texts()
        with self.state.lock:
            for p in points:
                p.warnings = leak_warnings(p, texts, self._deck_name)
            self.drafts, self.notes = list(points), list(notes)
        self.state._changed()

    def add_draft(self, page: int, stage: str) -> str:
        self._need_on()
        if stage not in STAGES:
            raise ValueError(f"沒有這個階段：{stage}")
        if self.state.answer_deck is None:
            raise RuntimeError("目前沒有開啟簡報")
        pid = uuid.uuid4().hex[:8]
        with self.state.lock:
            if not self.drafts:
                self.drafts = copy.deepcopy(self.points)
            self.drafts.append(CasePoint(pid, int(page), stage, ""))
        self.state._changed()
        return pid

    def _draft(self, pid: str) -> CasePoint:
        p = next((p for p in self.drafts if p.id == pid), None)
        if p is None:
            raise LookupError("找不到這個草稿")
        return p

    def update_draft(self, pid: str, **fields) -> None:
        """改草稿的欄位（格式同 CasePoint.to_dict()），並重新做透露檢查。空白的項目直接略過。"""
        self._need_on()
        if "stage" in fields and fields["stage"] not in STAGES:
            raise ValueError(f"沒有這個階段：{fields['stage']}")
        for name in ("followups", "answer_terms"):
            if name in fields:
                fields[name] = [t.strip() for t in fields[name] if t.strip()]
        if "key_points" in fields:
            fields["key_points"] = [KeyPoint(k["text"].strip(), k.get("page"), k.get("quote") or "")
                                    for k in fields["key_points"] if k["text"].strip()]
        texts = self.state.deck_texts()
        with self.state.lock:
            p = self._draft(pid)
            if fields.get("page", p.page) != p.page:
                p.stale = ""  # 換了頁，原本「內容已改」的說明不再適用
            for name in ("page", "stage", "question", "key_points", "followups", "answer_terms"):
                if name in fields:
                    setattr(p, name, fields[name])
            p.warnings = leak_warnings(p, texts, self._deck_name)
        self.state._changed()

    def remove_draft(self, pid: str) -> None:
        self._need_on()
        with self.state.lock:
            self.drafts.remove(self._draft(pid))
        self.state._changed()

    def edit_approved(self) -> None:
        """把核准過的提問複製成草稿來改；重新核准之前，現場用的仍是原本那份。"""
        self._need_on()
        with self.state.lock:
            if self.drafts:
                raise RuntimeError("還有沒核准的草稿")
            self.drafts, self.notes = copy.deepcopy(self.points), []
        self.state._changed()

    def approve(self) -> list[str]:
        """核准整份草稿並存檔。回傳不能核准的原因；空串列＝已核准。"""
        self._need_on()
        st = self.state
        deck = st.answer_deck
        if deck is None or not self.drafts:
            return ["還沒有提問可以核准"]
        texts = st.deck_texts()
        prints = [page_print(deck.page_text(i)) for i in range(deck.page_count)]
        with st.lock:
            if st.answer_deck is not deck:
                return ["簡報剛換過，請看過提問再核准"]
            problems = check_points(self.drafts, deck.page_count)
            for p in self.drafts:
                seen, p.warnings = p.warnings, leak_warnings(p, texts, deck.name)
                if set(p.warnings) - set(seen):  # 例：看過草稿之後圖片才辨識完
                    problems.append(f"第 {p.page} 頁有新的透露警示，看過後再按一次核准")
            if not problems:
                approved = sorted(copy.deepcopy(self.drafts), key=lambda p: p.page)
                for p in approved:
                    p.page_print, p.stale = prints[p.page - 1], ""
                try:
                    save_points(store_path(st.config.folder("題庫"), deck.name), deck.name, deck.content_hash,
                                approved, datetime.now())
                except OSError as e:
                    problems = [f"存檔失敗：{e}"]
                else:
                    self.points, self.drafts, self.notes = approved, [], []
        st._changed()
        return problems

    # ---- 現場 ----

    def current_point(self) -> CasePoint | None:
        """目前這一頁可以發出的提問。播放臨時簡報（摘要、OE）時沒有。"""
        st = self.state
        if not self.enabled or st.deck is None or st.summary_path is not None:
            return None
        return next((p for p in self.points if p.page == st.page + 1 and not p.stale), None)

    def is_open(self) -> bool:
        return self.session is not None and self.session.status != "ended"

    def keeps_drawer(self, route: str) -> bool:
        """提問中，簡報內容的回答不換上投影：答案可能在後面幾頁。"""
        return self.is_open() and route in ("deck", "page")

    def ask(self, pid: str | None = None) -> CaseSession:
        """發出目前這一頁的提問；指定 pid 時發出那一題，並翻到它那一頁。不能發出時不翻頁。"""
        self._need_on()
        st = self.state
        with st.lock:
            if self.is_open():
                raise RuntimeError("提問進行中")
            if st.run_is_open():
                raise RuntimeError("有題目開放中，請先公布答案或收卷")
            if not st.presenting or st.deck is None or st.summary_path is not None:
                raise RuntimeError("正在播放病例簡報時才能發出提問")
            point = next((p for p in self.points if (p.id == pid if pid else p.page == st.page + 1)), None)
            if point is None:
                raise LookupError("找不到這個提問" if pid else "這一頁沒有核准的提問")
            if point.stale:
                raise LookupError(f"{point.stale}，請重新核准")
            usable = [p for p in self.points if not p.stale]
            self.session = CaseSession(copy.deepcopy(point), st.deck.name, usable.index(point) + 1, len(usable))
            st.drawer, self.notice = "case", ""
            st.clear_for_question()
            if st.page != point.page - 1:
                st.goto(point.page - 1)  # 提問已經開始，這時翻頁不會自動派那一頁的題庫題
        eventlog.log("case_ask", page=point.page, stage=point.stage)
        st._changed()
        return self.session

    def show(self) -> None:
        """投影抽屜切回提問。"""
        with self.state.lock:
            if not self.is_open():
                raise RuntimeError("目前沒有進行中的提問")
            self.state.drawer, self.notice = "case", ""
            self.state.clear_overlays()
        self.state._changed()

    def show_followup(self, text: str) -> list[str]:
        """把一句追問放上投影；疑似有識別資訊就不放，回傳種類。"""
        text = " ".join(text.split())
        with self.state.lock:
            if not self.is_open():
                raise RuntimeError("目前沒有進行中的提問")
            if not text:
                raise ValueError("追問是空的")
            if len(text) > MAX_FOLLOWUP:
                raise ValueError(f"追問最多 {MAX_FOLLOWUP} 字")
            kinds = phi_labels(text)
            if kinds:
                return kinds
            for kept in (self.session.shown, self.session.projected):
                if text not in kept:
                    kept.append(text)
            self.state.drawer, self.notice = "case", ""  # 抽屜正在顯示別的內容時也要看得到
            self.state.clear_overlays()
        self.state._changed()
        return []

    def hide_followup(self, text: str) -> None:
        text = " ".join(text.split())
        with self.state.lock:
            if self.is_open() and text in self.session.shown:
                self.session.shown.remove(text)
        self.state._changed()

    def show_key_points(self, shown: bool) -> None:
        """把參考重點一次全部放上投影或收回。內容核准時檢查過，這裡不能改字，所以不再檢查。"""
        with self.state.lock:
            if not self.is_open():
                raise RuntimeError("目前沒有進行中的提問")
            s = self.session
            if not s.point.key_points:
                raise LookupError("這一題沒有參考重點")
            s.points_shown = shown
            if shown:
                s.points_projected = True
                self.state.drawer, self.notice = "case", ""  # 抽屜正在顯示別的內容時也要看得到
                self.state.clear_overlays()
        self.state._changed()

    def note_lookup(self, answer) -> None:
        """提問中查過的文獻問題與文獻清單，寫進這次提問的紀錄。呼叫端持有 state.lock。"""
        if not self.is_open():
            return
        if answer.route in LITERATURE_ROUTES and answer.status == "answered":
            self.session.lookups.append({
                "question": answer.interpreted or answer.question,
                "citations": [{"title": str(r.get("title") or ""), "doi": str(r.get("doi") or "")}
                              for r in answer.references.values()]})

    def end(self, next_page: bool = False) -> None:
        """結束提問並存紀錄；next_page：接著翻到提問頁的下一頁。沒有進行中的提問時什麼都不做。"""
        st = self.state
        with st.lock:
            if not self.is_open():
                return
            s = self.session
            s.end()
            self.notice = ""
            if st.drawer == "case" or next_page:
                st.drawer, st.teacher_shown = "hidden", []
            if next_page:
                if st.summary_path is not None:
                    st.stop_presenting()  # 先離開 OE／摘要簡報，回到病例簡報
                st.goto(s.point.page)  # page 從 1 起算，goto 從 0 起算：正好是下一頁；最後一頁時停在原頁
        data = s.record()
        try:
            save_case_record(st.config.folder("紀錄"), s.deck_name, data)
        except Exception as e:
            st.warnings.append(f"提問紀錄寫入失敗：{e}")
        eventlog.log("case_end", followups=len(data["followups"]), key_points=len(data["key_points"]))
        st._changed()

    def page_blocked(self, source: str) -> None:
        """有人想用語音翻頁，被擋下來：告訴主持人為什麼沒反應。"""
        eventlog.log("page_blocked", source=source)
        if self.notice != "提問中，語音翻頁暫停":
            self.notice = "提問中，語音翻頁暫停"
            self.state._changed()

    def display_view(self) -> dict | None:
        return self.session.view_for_display() if self.is_open() else None

    # ---- 主持人畫面 ----

    def _point_view(self, p: CasePoint) -> dict:
        return p.to_dict() | {"stale": p.stale, "stage_label": STAGES[p.stage],
                              "bank": (self._deck_name, p.page) in self.state.bank}

    def host_view(self) -> dict:
        if not self.enabled:
            return {"enabled": False}
        current = self.current_point()
        return {"enabled": True, "points": [self._point_view(p) for p in self.points],
                "drafts": [self._point_view(p) for p in self.drafts], "notes": list(self.notes),
                "notice": self.notice,
                "job": dict(self.job) if self.job else None, "current": current.id if current else None}
