"""防漏總測試：簡報文字會送給 AI 的每一條路徑，都只能送出遮蔽後的文字。

新增會送出簡報文字的功能時：從 state.masks.pages() 拿文字，並把那條路徑加進 run_every_path。病例全部虛構。
"""
import re
from pathlib import Path

import pymupdf
import pytest

from xiaoshen.jobs import JobRunner
from xiaoshen.library import Library
from xiaoshen.mask_desk import NOT_CONFIRMED
from xiaoshen.oe_client import OEError
from xiaoshen.source_view import DECK_LABEL, SourceViewer
from xiaoshen.vocabulary import deck_context

SRC = Path(__file__).resolve().parents[1] / "src" / "xiaoshen"
SECRETS = ["王小明", "小明", "Wang Xiaoming", "1234567", "7654321", "12 床", "0912-345-678"]
PAGES = ["王小明 Bartter 病例\n病歷號 1234567  12 床", "Potassium 2.1 chloride 80\nWang Xiaoming 0912-345-678",
         "Diagnosis Bartter syndrome confirmed"]
QUOTE = "Potassium 2.1 chloride 80"


class ByPrompt:
    """假 AI：記下收到的每個字，依用途回一份能讓流程走下去的答案。"""

    def __init__(self):
        self.sent: list[str] = []

    def generate_json(self, model, system, prompt, schema, timeout=90, thinking=""):
        self.sent.append(system + "\n" + prompt)
        props = schema.get("properties", {})
        if "questions" in props:
            return {"questions": [{"stem": "K?", "options": ["2.1", "4.0"], "answer_index": 0, "explanation_zh": "低",
                                   "quote": QUOTE, "source_label": DECK_LABEL, "page": 2}]}
        if "points" in props:
            return {"points": [{"page": 2, "stage": "differential", "question": "想到什麼？", "followups": [],
                                "answer_terms": [], "key_points": [{"text_zh": "低鉀", "quote": QUOTE, "page": 2}]}]}
        if "groups" in props:
            return {"groups": [], "followups": [], "search_question": ""}
        return {"status": "not_found", "summary_zh": "", "clarify_zh": "", "cards": []}


@pytest.fixture
def case(state_factory, tmp_path):
    st = state_factory()
    path = st.config.folder("簡報") / "王小明 1234567.pdf"
    doc = pymupdf.open()
    for text in PAGES:
        doc.new_page().insert_text((72, 72), text, fontname="china-t")
    doc.save(path)
    doc.close()
    st.play(path)
    st.page_ocr = {2: "檢驗報告 王 小明 7654321"}
    st.ocr_progress = {"done": 1, "total": 1}
    llm, asked = ByPrompt(), []

    def ask(q, script, **kw):
        asked.append(q)
        raise OEError("測試不連線")

    jr = JobRunner(st, llm, st.config, Library(st.config.folder("參考資料")), ask=ask,
                   pubmed=lambda q, *a, **k: asked.append(q) or [], knowledge_fallback=True)
    return st, jr, llm, asked


def confirm(st):
    st.masks.confirm(st.answer_deck.content_hash, ["王小明、小明", "Wang Xiaoming"], [])


def run_every_path(st, jr) -> set[str]:
    """把每一條路徑跑一遍；回傳跑過的名稱。還沒確認時有些會直接拒絕，照樣往下跑。"""
    done = set()

    def go(name, fn):
        try:
            fn()
        except (RuntimeError, ValueError, LookupError):
            pass
        jr.wait_idle()
        done.add(name)

    for route in ("deck", "page", "openevidence", "pubmed"):
        for spoken in (False, True):
            go(f"ask-{route}-{spoken}", lambda: jr.ask("王小明為什麼低血鉀？", route, [], spoken=spoken, confirmed=True))
    go("quiz", lambda: jr.make_quiz(3, "deck", [], "王小明的重點"))
    go("regenerate", lambda: jr.regenerate(st.drafts[0].id if st.drafts else ""))
    go("quiz-auto", lambda: jr.make_quiz(1, "deck", [], ""))
    go("vocabulary-spoken", lambda: jr.propose_spoken("王小明 Bartter 怎麼治療"))
    go("vocabulary-wake", lambda: jr.llm.sent.append(deck_context(st)()))

    viewer = SourceViewer(st, jr.library)
    viewer._page_deck = st.deck
    st.source_view = {"kind": "page", "doc": DECK_LABEL, "page": 1, "card": 1, "citation": "今天的簡報 第 1 頁"}
    go("summary", lambda: jr.summarize_source(viewer))
    st.source_view = None

    st.cases.set_enabled(True)
    go("suggest", jr.suggest_case)
    return done


def leaked(texts: list[str]) -> set[str]:
    return {s for s in SECRETS for t in texts if s in t or s in re.sub(r"\s+", "", t)}


def test_no_path_sends_an_identifier(case):
    st, jr, llm, asked = case
    confirm(st)
    before = len(llm.sent)
    run_every_path(st, jr)
    assert leaked(llm.sent) == set() and leaked(asked) == set()
    body = "\n".join(llm.sent[before:])
    assert "病人A" in body and "Potassium 2.1" in body and "Diagnosis Bartter" in body  # 真的有送出簡報內容
    assert sum("Potassium 2.1" in t for t in llm.sent) >= 8  # 問答 4、出題 3、整理、建議


def test_nothing_from_the_deck_is_sent_before_confirmation(case):
    st, jr, llm, asked = case
    run_every_path(st, jr)
    sent = "\n".join(llm.sent + asked)
    assert "Potassium" not in sent and "syndrome confirmed" not in sent and "病例" not in "\n".join(asked)
    assert "1234567" not in sent and "12 床" not in sent


def test_people_are_told_to_confirm_first(case):
    st, jr, llm, _ = case
    jr.ask("重點是什麼？", "deck", [])
    jr.wait_idle()
    assert st.answer.status == "error" and st.answer.error == NOT_CONFIRMED
    jr.make_quiz(3, "deck", [], "")
    jr.wait_idle()
    assert NOT_CONFIRMED in st.draft_notes[0]
    st.cases.set_enabled(True)
    with pytest.raises(RuntimeError, match=NOT_CONFIRMED):
        jr.suggest_case()
    viewer = SourceViewer(st, jr.library)
    viewer._page_deck = st.deck
    st.source_view = {"kind": "page", "doc": DECK_LABEL, "page": 1, "card": 1, "citation": ""}
    jr.summarize_source(viewer)
    jr.wait_idle()
    assert NOT_CONFIRMED in st.summary_note and llm.sent == []


def test_wake_vocabulary_follows_the_confirmation(case):
    st, _, _, _ = case
    ctx = deck_context(st)
    assert ctx() == ""
    confirm(st)
    assert "Bartter" in ctx() and leaked([ctx()]) == set()


def test_reference_documents_are_not_masked(case, make_pdf):
    st, jr, llm, _ = case
    make_pdf(["PMID 33123456 dosing table for captopril"], folder=st.config.folder("參考資料"), name="R.pdf")
    jr.library.refresh()
    jr.ask("劑量？", "references", [])
    jr.wait_idle()
    assert "33123456" in "\n".join(llm.sent)


def test_only_known_files_read_raw_slide_text():
    """直接讀原文的地方只能是這些；要送給 AI 的一律走 masks.pages()。"""
    allowed = {
        "deck.py", "state.py", "mask_desk.py",  # 定義與出口
        "library.py", "source_view.py",         # 參考資料（文獻，不是病例）
        "case_desk.py", "slide_ocr.py",         # 只在這台電腦上比對
        "voice_tools.py",                       # 念 OE 簡報目前這一頁（文獻內容）
    }
    using = {p.name for p in SRC.glob("*.py") if re.search(r"\b(?:page_text|deck_texts)\(", p.read_text(encoding="utf-8"))}
    assert using <= allowed, using - allowed
