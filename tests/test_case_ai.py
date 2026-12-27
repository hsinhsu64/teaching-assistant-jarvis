"""病例討論的 AI 呼叫：輸出逐項核對，不信任模型自己說的出處。病例都是虛構的。"""
import pytest
from fakes import FakeLLM

from xiaoshen.case_ai import MAX_POINTS, suggest_points

PAGES = ["Infant with vomiting", "K 2.1, Cl 80, HCO3 38", "Urine chloride was 8 mmol/L", "Final: pyloric stenosis"]


def raw(page=2, quote="Urine chloride was 8 mmol/L", kp_page=3, **kw):
    return {"page": page, "stage": "differential", "question": "請寫下前 3 個鑑別診斷",
            "key_points": [{"text_zh": "尿氯低", "quote": quote, "page": kp_page}],
            "followups": ["a？", "b？", "c？", "d？"], "answer_terms": ["pyloric stenosis"], **kw}


def suggest(*items, pages=PAGES):
    return suggest_points(pages, FakeLLM({"points": list(items)}), "m", 10_000)


def test_only_grounded_key_points_survive():
    good = raw()
    good["key_points"].append({"text_zh": "捏造", "quote": "Urine chloride was 80 mmol/L", "page": 3})
    points, notes = suggest(good, raw(page=3, quote="serum sodium was 120 mmol/L"))
    assert [(p.page, [k.text for k in p.key_points]) for p in points] == [(2, ["尿氯低"])]
    assert (points[0].key_points[0].page, points[0].key_points[0].quote) == (3, "Urine chloride was 8 mmol/L")
    assert notes == ["要求 3–5 個提問，通過核對 1 個"]
    assert len(points[0].followups) == 3 and points[0].answer_terms == ["pyloric stenosis"]


def test_bad_pages_stages_and_duplicates():
    points, notes = suggest(raw(), raw(question="第二個"), raw(page=9), raw(page=3, stage="nope"), raw(page=1, question=" "), "junk")
    assert [p.question for p in points] == ["請寫下前 3 個鑑別診斷"]
    assert "第 2 頁有兩個提問，只保留第一個" in notes


def test_points_come_back_in_page_order_and_capped():
    pages = [f"Slide {i}: urine chloride was {i} mmol/L" for i in range(1, 9)]
    items = [raw(page=i, quote=f"urine chloride was {i} mmol/L", kp_page=i) for i in range(8, 0, -1)]
    points, _ = suggest(*items, pages=pages)
    assert len(points) == MAX_POINTS and [p.page for p in points] == sorted(p.page for p in points)
    assert len({p.id for p in points}) == MAX_POINTS


@pytest.mark.parametrize("resp", [{}, {"points": "x"}, [], {"points": None}])
def test_malformed_suggestion_raises(resp):
    with pytest.raises(ValueError, match="格式"):
        suggest_points(PAGES, FakeLLM(resp), "m", 10_000)


def test_too_long_or_unreadable_deck_is_refused_before_calling():
    llm = FakeLLM({"points": []})
    with pytest.raises(ValueError, match="太大"):
        suggest_points(["x" * 200], llm, "m", 100)
    with pytest.raises(ValueError, match="沒有可讀的文字"):
        suggest_points(["", ""], llm, "m", 100)
    assert llm.calls == []


def test_prompt_marks_pages_and_states_the_rules():
    llm = FakeLLM({"points": []})
    suggest_points(PAGES, llm, "m", 10_000)
    call = llm.calls[0]
    assert "[病例簡報 第 2 頁]\nK 2.1, Cl 80, HCO3 38" in call["prompt"]
    for rule in ("教學", "還沒有揭曉", "逐字", "3–5", "口頭回答"):
        assert rule in call["system"]


def test_codes_are_explained_to_the_model():
    """送來的文字已遮蔽：代號不該出現在投影給學員看的提問與追問裡。"""
    llm = FakeLLM({"points": []})
    suggest_points(["病人A 〔病歷號1〕", PAGES[1]], llm, "m", 100000)
    assert "病人A 〔病歷號1〕" in llm.calls[0]["prompt"] and "代號，不要寫進" in llm.calls[0]["system"]
