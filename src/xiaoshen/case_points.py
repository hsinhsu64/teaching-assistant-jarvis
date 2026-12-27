"""病例討論的提問：資料、透露檢查、核准檢查、存讀檔與簡報改版的判斷。

一個提問對應簡報的一頁。老師核准後存成「題庫\\病例提問\\{簡報檔名}.json」，打開簡報時載入。
透露檢查與個資檢查都只比對文字：同義詞、縮寫、圖片裡沒辨識到的字查不出來，最後靠老師看過。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .deid import KIND_LABEL
from .grounding import normalize
from .phi import find_phi_kinds

STAGES = {"summary": "病例摘要", "differential": "鑑別診斷", "analysis": "分析比較", "plan": "處置計畫"}
FOLDER = "病例提問"
MAX_QUESTION = 200
MAX_FOLLOWUP = 120
MAX_FOLLOWUPS = 3
MIN_PRINT_CHARS = 20  # 文字比這少的多半是圖片頁，文字指紋不可靠


@dataclass
class KeyPoint:
    text: str
    page: int | None = None  # 老師自己寫的沒有頁碼與原文
    quote: str = ""


@dataclass
class CasePoint:
    id: str
    page: int  # 從 1 起算
    stage: str
    question: str
    key_points: list[KeyPoint] = field(default_factory=list)
    followups: list[str] = field(default_factory=list)
    answer_terms: list[str] = field(default_factory=list)  # 答案的關鍵詞：只用來檢查有沒有提早透露
    page_print: str = ""
    warnings: list[str] = field(default_factory=list)  # 存檔的是老師核准時看過的透露警示
    stale: str = ""  # 待重核的原因；讀檔時判斷，不存檔

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("stale")
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "CasePoint":
        if d["stage"] not in STAGES:
            raise ValueError(f"沒有這個階段：{d['stage']}")
        return cls(id=str(d["id"]), page=int(d["page"]), stage=d["stage"], question=str(d["question"]),
                   key_points=[KeyPoint(str(k["text"]), k.get("page"), str(k.get("quote") or ""))
                               for k in d.get("key_points", [])],
                   followups=[str(f) for f in d.get("followups", [])],
                   answer_terms=[str(t) for t in d.get("answer_terms", [])],
                   page_print=str(d.get("page_print", "")),
                   warnings=[str(w) for w in d.get("warnings", [])])


def phi_labels(text: str) -> list[str]:
    """疑似個資的種類（去重）。只說種類，不重複命中的內容。"""
    names = [KIND_LABEL.get(kind, KIND_LABEL["other"]) for _, kind in find_phi_kinds(text)]
    return list(dict.fromkeys(names))


def contains_term(text: str, term: str) -> bool:
    """文字裡有沒有這個詞。英文要整個字相符（TB 不算出現在 outbreak）；中文略過空白與換行。"""
    t, x = normalize(term), normalize(text)
    if not t:
        return False
    if t.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", x) is not None
    return re.sub(r"\s+", "", t) in re.sub(r"\s+", "", x)


def leak_warnings(point: CasePoint, pages: list[str], deck_name: str) -> list[str]:
    """答案關鍵詞出現在學員回答前看得到的地方：第 1 頁到提問頁、提問、追問、簡報檔名（手機頁會顯示）。"""
    places = [(f"第 {i} 頁已出現", text) for i, text in enumerate(pages[:max(point.page, 0)], 1)]
    places += [("提問裡出現", point.question), ("追問裡出現", "\n".join(point.followups)), ("簡報檔名出現", deck_name)]
    terms = list(dict.fromkeys(t.strip() for t in point.answer_terms if t.strip()))
    return [f"{where}「{term}」" for where, text in places for term in terms if contains_term(text, term)]


def check_points(points: list[CasePoint], page_count: int) -> list[str]:
    """不能核准的原因；空串列＝可以核准。透露警示不擋（由老師判斷）。"""
    problems: list[str] = []
    for p in points:
        if not 1 <= p.page <= page_count:
            problems.append(f"沒有第 {p.page} 頁，這份簡報共 {page_count} 頁")
            continue
        where = f"第 {p.page} 頁的"
        if not p.question.strip():
            problems.append(f"{where}提問是空的")
        if len(p.question) > MAX_QUESTION:
            problems.append(f"{where}提問超過 {MAX_QUESTION} 字")
        if len(p.followups) > MAX_FOLLOWUPS:
            problems.append(f"{where}追問超過 {MAX_FOLLOWUPS} 個")
        if any(len(f) > MAX_FOLLOWUP for f in p.followups):
            problems.append(f"{where}追問超過 {MAX_FOLLOWUP} 字")
        parts = [("提問", [p.question]), ("參考重點", [s for k in p.key_points for s in (k.text, k.quote)]),
                 ("追問", p.followups)]
        for name, texts in parts:  # 逐段檢查：接在一起會把兩段的數字拼成日期或病歷號
            kinds = list(dict.fromkeys(label for t in texts for label in phi_labels(t)))
            if kinds:
                problems.append(f"{where}{name}疑似含{'、'.join(kinds)}")
    pages = [p.page for p in points]
    problems += [f"第 {n} 頁有兩個提問" for n in sorted({n for n in pages if pages.count(n) > 1})]
    return problems


def page_print(text: str) -> str:
    """一頁文字的指紋：簡報改版後看提問頁有沒有變。文字太少（多半是圖片頁）回空字串。"""
    t = normalize(text)
    if len(re.sub(r"\s+", "", t)) < MIN_PRINT_CHARS:
        return ""
    return hashlib.sha1(t.encode("utf-8")).hexdigest()


def store_path(bank_folder: Path, deck_name: str) -> Path:
    return Path(bank_folder) / FOLDER / f"{deck_name}.json"


def save_points(path: Path, deck_name: str, content_hash: str, points: list[CasePoint], now: datetime) -> None:
    data = {"version": 1, "deck": deck_name, "content_hash": content_hash,
            "approved_at": now.isoformat(timespec="seconds"), "points": [p.to_dict() for p in points]}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)  # 寫好才換上：寫到一半斷電也不會壞掉原本那份


def load_points(path: Path, deck_name: str, content_hash: str, pages: list[str]) -> tuple[list[CasePoint], str]:
    """回傳（提問，警告）。簡報和核准時不同版本時，逐一判斷要不要重核（stale）。
    pages 是不含圖片辨識的頁文字：辨識結果晚到，也可能每次略有不同，不能拿來判斷改版。"""
    if not path.exists():
        return [], ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        points = [CasePoint.from_dict(d) for d in data["points"]]
        same = data.get("content_hash") == content_hash
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], f"病例提問檔讀不到，這次當作沒有提問：{path.name}"
    if not same:
        prints = [page_print(t) for t in pages]
        for p in points:
            p.stale = _stale_reason(p, pages, prints, deck_name)
    return points, ""


def _stale_reason(p: CasePoint, pages: list[str], prints: list[str], deck_name: str) -> str:
    same_text = [i for i, h in enumerate(prints, 1) if h and h == p.page_print]
    moved = f"，可能移到第 {same_text[0]} 頁" if len(same_text) == 1 and same_text[0] != p.page else ""
    if not 1 <= p.page <= len(pages):
        return f"簡報改版後沒有第 {p.page} 頁{moved}"
    if not p.page_print:
        return f"第 {p.page} 頁以圖片為主，簡報改版後要重核"
    if prints[p.page - 1] != p.page_print:
        return f"第 {p.page} 頁內容已改{moved}"
    return next((w for w in leak_warnings(p, pages, deck_name) if w not in p.warnings), "")
