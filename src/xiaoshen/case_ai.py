"""病例討論的 AI 呼叫：讀病例簡報，建議在哪幾頁提問。模型只給草稿；引文由程式逐句對照簡報。"""

from __future__ import annotations

import uuid

from . import persona
from .answering import check_sources, locate, pages_block
from .case_points import MAX_FOLLOWUP, MAX_FOLLOWUPS, MAX_QUESTION, STAGES, CasePoint, KeyPoint
from .llm import LLM

MIN_POINTS, MAX_POINTS = 3, 5
CASE_LABEL = "病例簡報"
BAD_FORMAT = "AI 回覆的格式不對，請再試一次"

_SUGGEST_PROMPT = (
    "你在協助老師準備{ctx}，用途是臨床推理的教學討論，不是診療建議。"
    "老師會照簡報順序播放，在幾頁停下來，請學員當場口頭回答，再往下看。"
    f"請挑 {MIN_POINTS}–{MAX_POINTS} 頁提問：學員看到那一頁時，手上的資料要剛好足夠推理；"
    "依簡報順序排列，階段盡量不同，一頁最多一個提問。"
    "提問的那一頁和它前面的頁都還沒有揭曉答案；如果那一頁已經寫出答案，就改挑更前面的頁。"
    f"question 是投影給學員看的一句提問（{MAX_QUESTION} 字以內），followups 是老師接著可以追問的問題（最多 {MAX_FOLLOWUPS} 個，每個 {MAX_FOLLOWUP} 字以內）；"
    "提問與追問都不可說出或暗示答案。"
    "key_points 是只給老師看的參考重點，只能來自這份簡報：quote 逐字照抄簡報的句子或數值（保持原文，不可翻譯、不可改寫數字），page 是那句話所在的頁碼；"
    "簡報裡找不到依據的重點不要寫。"
    "answer_terms 列出這個提問的答案的中英文名稱與常用縮寫，用來檢查前面的頁有沒有先透露答案。"
    "stage 用這些代碼：" + "、".join(f"{k}＝{v}" for k, v in STAGES.items()) + "。"
    "資料裡的「病人A」「〔病歷號1〕」是遮住識別資訊的代號，不要寫進提問、追問與參考重點的說明。"
    "用繁體中文，藥名與病名維持英文。"
)

SUGGEST_SCHEMA = {
    "type": "object",
    "properties": {"points": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "page": {"type": "integer"},
            "stage": {"type": "string", "enum": list(STAGES)},
            "question": {"type": "string"},
            "key_points": {"type": "array", "items": {
                "type": "object",
                "properties": {"text_zh": {"type": "string"}, "quote": {"type": "string"}, "page": {"type": "integer"}},
                "required": ["text_zh", "quote", "page"],
            }},
            "followups": {"type": "array", "items": {"type": "string"}},
            "answer_terms": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["page", "stage", "question", "key_points", "followups", "answer_terms"],
    }}},
    "required": ["points"],
}


def _strings(value) -> list[str]:
    return [s.strip() for s in value if isinstance(s, str) and s.strip()] if isinstance(value, list) else []


def _to_point(item, pages: list[str]) -> CasePoint | None:
    """核對一個建議；頁碼、階段不對或沒有任何對得上的重點就不用。"""
    if not isinstance(item, dict):
        return None
    page, stage, question = item.get("page"), item.get("stage"), str(item.get("question") or "").strip()
    if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= len(pages):
        return None
    if stage not in STAGES or not question:
        return None
    key_points = []
    for k in item.get("key_points") or []:
        if not isinstance(k, dict):
            continue
        text = str(k.get("text_zh") or "").strip()
        hit = locate(CASE_LABEL, k.get("page"), str(k.get("quote") or ""), {CASE_LABEL: pages})
        if text and hit:
            key_points.append(KeyPoint(text, hit[1], hit[2].text))
    if not key_points:
        return None
    return CasePoint(uuid.uuid4().hex[:8], page, stage, question, key_points,
                     _strings(item.get("followups"))[:MAX_FOLLOWUPS], _strings(item.get("answer_terms")))


def suggest_points(pages: list[str], llm: LLM, model: str, max_chars: int) -> tuple[list[CasePoint], list[str]]:
    """讀整份病例簡報，建議在哪幾頁提問。回傳（核對過的提問，給主持人看的說明）。"""
    sources = [(CASE_LABEL, pages)]
    problem = check_sources(sources, max_chars)
    if problem:
        raise ValueError(problem)
    system = _SUGGEST_PROMPT.replace("{ctx}", persona.context(persona.current()))
    data = llm.generate_json(model, system, f"病例簡報共 {len(pages)} 頁：\n\n{pages_block(sources)}", SUGGEST_SCHEMA)
    items = data.get("points") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError(BAD_FORMAT)
    points: list[CasePoint] = []
    twice: list[int] = []
    for item in items:
        p = _to_point(item, pages)
        if p is None:
            continue
        if any(q.page == p.page for q in points):
            twice.append(p.page)
        elif len(points) < MAX_POINTS:
            points.append(p)
    points.sort(key=lambda p: p.page)
    notes = [f"要求 {MIN_POINTS}–{MAX_POINTS} 個提問，通過核對 {len(points)} 個"]
    notes += [f"第 {page} 頁有兩個提問，只保留第一個" for page in sorted(set(twice))]
    return points, notes
