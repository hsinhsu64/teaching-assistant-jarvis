"""簡報文字送給 AI 的唯一出口：主持人確認過遮蔽表，才拿得到（已遮蔽的）文字。

每一份簡報（依內容，改過就算新的）確認一次。遮蔽表有真名，只存在這台電腦（store），不進雲端硬碟；
30 天沒用到就刪除。沒有設定 store 時只放在記憶體。
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from . import eventlog
from .deid import KIND_LABEL
from .masking import DeckMask, clean_names, guess_names

NOT_CONFIRMED = "請主持人先確認簡報要遮住的內容，才能讀簡報"
KEEP_DAYS = 30


class MaskNotConfirmed(ValueError):
    def __init__(self):
        super().__init__(NOT_CONFIRMED)


class MaskDesk:
    def __init__(self, state):
        self.state = state
        self.store: Path | None = None  # launcher 設定
        self.rev = 0                    # 每確認一次加 1：靠遮蔽文字算出來的東西（語音詞彙）據此重算
        self._masks: dict[str, tuple[str, DeckMask]] = {}  # 內容雜湊 → (簡報名稱, 遮蔽表)
        self._counts: dict[str, int] = {}
        self._lock = threading.RLock()

    # ---- 取得遮蔽表 ----

    def _mask(self, deck) -> DeckMask:
        with self._lock:
            if deck.content_hash not in self._masks:
                self._masks[deck.content_hash] = (deck.name, self._load(deck))
            return self._masks[deck.content_hash][1]

    def _load(self, deck) -> DeckMask:
        f = self._file(deck.content_hash)
        if f is not None and (saved := _read(f)) is not None:
            try:
                os.utime(f)  # 有用到：從今天重新算保留期限
            except OSError:
                pass
            return saved[1]
        old = self._previous(deck.name)  # 同名簡報的上一版：填過的姓名、取消過的勾選先帶進來，仍要再確認
        return DeckMask(old.names, old.off) if old is not None else DeckMask()

    def _previous(self, name: str) -> DeckMask | None:
        for old_name, mask in reversed(self._masks.values()):
            if old_name == name:
                return mask
        files = list(self.store.glob("*.json")) if self.store is not None and self.store.is_dir() else []
        for f in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True):
            saved = _read(f)
            if saved is not None and saved[0] == name:
                return saved[1]
        return None

    def _file(self, key: str) -> Path | None:
        return self.store / f"{key}.json" if self.store is not None else None

    def _save(self, deck, mask: DeckMask) -> None:
        f = self._file(deck.content_hash)
        if f is None:
            return
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"deck": deck.name} | mask.to_dict(), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, f)
        except OSError as e:
            self.state.warnings.append(f"遮蔽設定存不起來（{e.__class__.__name__}），這次可以用，下次啟動要再確認一次")

    def cleanup(self, now: datetime) -> None:
        if self.store is None or not self.store.is_dir():
            return
        limit = (now - timedelta(days=KEEP_DAYS)).timestamp()
        for f in self.store.glob("*.json"):
            try:
                if f.stat().st_mtime < limit:
                    f.unlink()
            except OSError:
                pass  # 下次啟動再刪

    # ---- 送給 AI 的文字 ----

    def confirmed(self, deck=None) -> bool:
        deck = deck or self.state.answer_deck
        return deck is not None and self._mask(deck).confirmed

    def pages(self, deck=None, ocr: bool = True) -> list[str]:
        """逐頁的遮蔽後文字（預設是「今天的簡報」）；沒確認過就丟 MaskNotConfirmed。沒有簡報時是空的。"""
        deck = deck or self.state.answer_deck
        if deck is None:
            return []
        if not self.confirmed(deck):
            raise MaskNotConfirmed()
        mask = self._mask(deck)
        known = len(mask.codes)
        out = [mask.apply(t) for t in self.state.deck_texts(deck, ocr=ocr)]
        if len(mask.codes) != known and mask.confirmed:
            self._save(deck, mask)  # 後來才找到的項目也要記住代號
        return out

    def text(self, text: str) -> str:
        """老師的問題、學員的回覆等文字送出前，用今天簡報的遮蔽表換掉姓名。"""
        deck = self.state.answer_deck
        return self._mask(deck).apply(text) if deck is not None else text

    # ---- 主持人畫面 ----

    def _current(self, key: str):
        deck = self.state.answer_deck
        if deck is None or deck.content_hash != key:
            raise LookupError("簡報已經換過，請重新確認")
        return deck

    def host_view(self) -> dict | None:
        """確認畫面的內容，含原文：只給這台電腦的主持人畫面，不放進快照。"""
        deck = self.state.answer_deck
        if deck is None:
            return None
        mask, pages = self._mask(deck), self.state.deck_texts(deck)
        items = mask.items(pages)
        self._count(deck, mask, items)
        return {"key": deck.content_hash, "confirmed": self.confirmed(deck),
                "names": list(mask.names) or ([] if mask.confirmed else guess_names(pages)),
                "items": [{"key": i.key, "text": i.text, "label": KIND_LABEL[i.kind], "code": i.code,
                           "pages": i.pages, "on": i.on} for i in items]}

    def preview(self, key: str, names: list[str], off: list[str]) -> list[str]:
        """照目前畫面上填的內容遮蔽，給主持人看；不改變任何設定。"""
        deck = self._current(key)
        trial = DeckMask(clean_names(names), off, self._mask(deck).codes)
        return [trial.apply(t) for t in self.state.deck_texts(deck)]

    def confirm(self, key: str, names: list[str], off: list[str]) -> None:
        """主持人確認。key 是畫面上那一份：簡報已經換掉就不算（LookupError）；姓名不合格丟 ValueError。"""
        names = clean_names(names)
        deck = self._current(key)
        mask = self._mask(deck)
        pages = self.state.deck_texts(deck)
        with self._lock:
            mask.names, mask.off, mask.confirmed = names, set(off), True
            items = mask.items(pages)
            self._count(deck, mask, items)
            self._save(deck, mask)
            self.rev += 1
        eventlog.log("deck_mask", items=len(items), names=len(names), off=sum(not i.on for i in items))
        self.state._changed()

    def _count(self, deck, mask: DeckMask, items) -> None:
        self._counts[deck.content_hash] = len(mask.names) + sum(i.on for i in items)

    def summary(self) -> dict | None:
        """放進主持人快照的部分（會經過對外通道）：只有狀態與數量。count 是 None 表示還沒算過。"""
        deck = self.state.answer_deck
        if deck is None:
            return None
        return {"key": deck.content_hash, "confirmed": self.confirmed(deck), "rev": self.rev,
                "count": self._counts.get(deck.content_hash)}


def _read(f: Path) -> tuple[str, DeckMask] | None:
    """讀不到或格式不對就當作沒有：會請主持人重新確認。"""
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return str(data["deck"]), DeckMask.from_dict(data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
