"""簡報文字送 AI 前的遮蔽表：識別資訊 → 代號。只在這台電腦上比對，投影片本身不變。

規則找得到的（病歷號、身分證字號、電話、床號）自動列入；姓名認不出來，由主持人輸入。
日期不處理：不當作識別資訊。
代號一旦給了就不變：圖片文字晚到、又找到新的項目時，前面的編號不會跟著跑。
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from .deid import KIND_LABEL, PERSON_PREFIX, _letters
from .phi import find_phi_spans

PERSON = "person"
_CJK = r"\u3400-\u9fff"
_IS_CJK = re.compile(f"[{_CJK}]")
_SPLIT = re.compile(r"[、，,;；\n]+")

# 投影片上寫明是姓名的欄位，先填好給主持人確認
_ZH_FIELD = re.compile(rf"姓名\s*[:：]?\s*([{_CJK}]{{2,4}})(?![{_CJK}○ＯO＊*])")
_EN_FIELD = re.compile(r"(?m)^\s*(?:Patient\s+)?Name\s*[:：][ \t]*([A-Z][A-Za-z'\-]+(?:[ \t,]+[A-Z][A-Za-z'\-]+){1,2})")
_NOT_NAMES = re.compile("病歷|年齡|性別|生日|床號|診斷|科別|日期|主治|醫師|身高|體重|電話|住址|地址|年紀|主訴|入院|出生")


@dataclass
class MaskItem:
    key: str
    text: str
    kind: str
    code: str
    pages: list[int]  # 從 1 起算
    on: bool = True   # 主持人取消勾選＝照原文送


def clean_names(raw: list[str]) -> list[str]:
    """主持人輸入的姓名：可用頓號、逗號分開。一個字會誤傷整份簡報，不收。"""
    out: list[str] = []
    for part in (p for s in raw for p in _SPLIT.split(s)):
        name = " ".join(part.split())
        if not name:
            continue
        if len(name.replace(" ", "")) < 2:
            raise ValueError("姓名至少要兩個字")
        if name not in out:
            out.append(name)
    return out


def guess_names(pages: list[str]) -> list[str]:
    """投影片上「姓名：」「Name:」後面的字。只是先幫忙填，仍要主持人看過。"""
    found: list[str] = []
    for page in pages:
        hits = [(m.start(), m.group(1)) for rx in (_ZH_FIELD, _EN_FIELD) for m in rx.finditer(page)]
        for _, name in sorted(hits):
            name = " ".join(name.split())
            if name not in found and not _NOT_NAMES.search(name):
                found.append(name)
    return found


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).upper()


def _hits(text: str) -> list[tuple[str, str, str]]:
    """規則命中的（key, 顯示的字, 類別）。同一處被好幾條規則命中時只留最長的那段。"""
    spans = sorted(find_phi_spans(text), key=lambda s: (s[0], -s[1]))
    out, end = [], -1
    for a, b, part, kind in spans:
        if b <= end:
            continue
        end = b
        whole = " ".join(text[a:b].split())
        if kind in ("chart", "phone"):  # 「病歷號 1234567」與單獨的 1234567 是同一個；電話不管有沒有分隔
            shown = re.search(r"\d+$", whole).group(0) if kind == "chart" else whole
            key = "no:" + re.sub(r"\D", "", shown)
        else:
            shown, key = whole, f"{kind}:{_squash(whole)}"
        out.append((key, shown, kind))
    return out


def _pattern(key: str) -> str:
    """key → 比對用的正則。字與字之間容許空白與換行（PDF 抽出來的字常被拆開）。"""
    kind, body = key.split(":", 1)
    if kind == "no":
        return r"(?<!\d)" + r"[-\s]?".join(body) + r"(?!\d)"
    left = r"(?<![A-Za-z\d])" if re.match(r"[A-Za-z\d]", body) else ""
    right = r"(?![A-Za-z\d])" if re.search(r"[A-Za-z\d]$", body) else ""
    if kind == PERSON:
        words = [r"\s*".join(map(re.escape, w)) if _IS_CJK.search(w) else re.escape(w) for w in body.split(" ")]
        return left + r"\s+".join(words) + right
    return left + r"\s*".join(map(re.escape, body)) + right


class DeckMask:
    """一份簡報的遮蔽表。confirmed：主持人看過、按過確認。"""

    def __init__(self, names=(), off=(), codes: dict[str, str] | None = None, confirmed: bool = False):
        self.names = list(names)
        self.off = set(off)
        self.codes: dict[str, str] = dict(codes or {})
        self.confirmed = confirmed
        self._lock = threading.RLock()

    # ---- 代號 ----

    def _learn(self, texts: list[str]) -> list[tuple[str, str, str, int]]:
        """掃過這些文字，新的項目給代號。回傳每一處命中（key, 顯示的字, 類別, 第幾段）。"""
        seen = [(*hit, i) for i, text in enumerate(texts) for hit in _hits(text)]
        body = "\n".join(texts)
        for name in sorted(self.names, key=lambda n: -len(_squash(n))):  # 長的先：小明沿用王小明的代號
            key = f"{PERSON}:{name}"
            if key not in self.codes:
                same = next((c for k, c in self.codes.items() if k.startswith(PERSON)
                             and re.search(_pattern(key), k[len(PERSON) + 1:], re.IGNORECASE)), None)
                self.codes[key] = same or self._new_code(PERSON, body)
        for key, _, kind, _ in seen:
            if key not in self.codes:
                self.codes[key] = self._new_code(kind, body)
        return seen

    def _new_code(self, kind: str, body: str) -> str:
        used, n = set(self.codes.values()), 0
        while True:
            code = PERSON_PREFIX + _letters(n) if kind == PERSON else f"〔{KIND_LABEL[kind]}{n + 1}〕"
            if code not in used and code not in body:  # 投影片上本來就寫著「病人A」時跳過
                return code
            n += 1

    # ---- 對外 ----

    def items(self, pages: list[str]) -> list[MaskItem]:
        """規則在這些頁找到的項目，依出現的順序。姓名不在這裡（主持人自己輸入的）。"""
        with self._lock:
            out: dict[str, MaskItem] = {}
            for key, shown, kind, i in self._learn(pages):
                item = out.setdefault(key, MaskItem(key, shown, kind, self.codes[key], [], key not in self.off))
                if i + 1 not in item.pages:
                    item.pages.append(i + 1)
            return list(out.values())

    def apply(self, text: str) -> str:
        """換成代號。換完再掃一次：換掉一段之後才成形的也要遮。"""
        with self._lock:
            for _ in range(3):
                self._learn([text])
                names = {f"{PERSON}:{n}" for n in self.names}
                keys = [k for k in self.codes if k not in self.off and (k in names or not k.startswith(PERSON))]
                if not keys:
                    return text
                keys.sort(key=len, reverse=True)
                rx = re.compile("|".join(f"(?P<k{i}>{_pattern(k)})" for i, k in enumerate(keys)), re.IGNORECASE)
                done = rx.sub(lambda m: self.codes[keys[int(m.lastgroup[1:])]], text)
                if done == text:
                    return done
                text = done
            return text

    def to_dict(self) -> dict:
        with self._lock:
            return {"names": list(self.names), "off": sorted(self.off), "codes": dict(self.codes),
                    "confirmed": self.confirmed}

    @classmethod
    def from_dict(cls, d: dict) -> "DeckMask":
        return cls([str(n) for n in d["names"]], [str(k) for k in d["off"]],
                   {str(k): str(v) for k, v in d["codes"].items()}, bool(d["confirmed"]))
