"""病例討論的提問資料：透露檢查、核准檢查、存讀檔與簡報改版。病例都是虛構的。"""
import json
from datetime import datetime

import pytest
from fakes import case_point as point

from xiaoshen.case_points import (KeyPoint, CasePoint, check_points, contains_term, leak_warnings, load_points,
                                  page_print, phi_labels, save_points, store_path)

NOW = datetime(2026, 12, 27, 8, 0)


@pytest.mark.parametrize("text,term,hit", [
    ("Final: GITELMAN syndrome", "Gitelman", True),
    ("an outbreak of cases", "TB", False),          # 英文要整個字
    ("possible TB, treat", "TB", True),
    ("診斷：巴特氏\n症候群", "巴特氏症候群", True),    # PDF 換行
    ("anything", "", False),
    ("anything", "  ", False),
])
def test_contains_term(text, term, hit):
    assert contains_term(text, term) is hit


def test_leaks_are_reported_where_students_can_see_them():
    pages = ["Gitelman conference", "K 2.1", "Final: Gitelman"]
    p = point(question="為什麼不是 Gitelman？", followups=["巴特氏症候群呢？"])
    assert leak_warnings(p, pages, "Gitelman case") == [
        "第 1 頁已出現「Gitelman」", "提問裡出現「Gitelman」",
        "追問裡出現「巴特氏症候群」", "簡報檔名出現「Gitelman」"]
    assert leak_warnings(point(), ["Intro", "K 2.1", "Final: Gitelman"], "Case 7") == []  # 後面的頁不算


def test_same_leak_in_two_followups_is_reported_once():
    p = point(followups=["Gitelman 嗎？", "為什麼是 Gitelman？"])
    assert leak_warnings(p, ["Intro", "K 2.1"], "Case 7") == ["追問裡出現「Gitelman」"]


def test_check_points_blocks_approval():
    assert check_points([point()], 3) == []
    assert check_points([point(question=" ")], 3) == ["第 2 頁的提問是空的"]
    assert check_points([point(page=9)], 3) == ["沒有第 9 頁，這份簡報共 3 頁"]
    assert check_points([point(page=0)], 3) == ["沒有第 0 頁，這份簡報共 3 頁"]
    assert check_points([point(), point(id="p2")], 3) == ["第 2 頁有兩個提問"]
    assert check_points([point(question="病歷號 1234567 的診斷？")], 3) == ["第 2 頁的提問疑似含病歷號"]
    assert check_points([point(followups=["12 床之後呢？"])], 3) == ["第 2 頁的追問疑似含床號"]
    assert check_points([point(followups=["2026/12/01 之後呢？"])], 3) == []  # 日期不處理
    assert check_points([point(key_points=[KeyPoint("12 床的病人")])], 3) == ["第 2 頁的參考重點疑似含床號"]


def test_check_points_limits_length():
    assert check_points([point(question="問" * 200, followups=["追" * 120])], 3) == []
    assert check_points([point(question="問" * 201)], 3) == ["第 2 頁的提問超過 200 字"]
    assert check_points([point(followups=["追" * 121])], 3) == ["第 2 頁的追問超過 120 字"]
    assert check_points([point(followups=["一？", "二？", "三？", "四？"])], 3) == ["第 2 頁的追問超過 3 個"]


def test_phi_labels_name_the_kind_not_the_content():
    assert phi_labels("病歷號 1234567，8A 病房 12 床，2026/12/01，又一個 7654321") == ["病歷號", "床號"]
    assert phi_labels("Na 118 K 2.1，BP 120/80，12/01 開始嘔吐，住院第 3 天，C3 正常、ASLO 200") == []


@pytest.mark.parametrize("text", [
    "BUN/Cr 45/1.8", "Na/K 118/2.1", "Na/K/Cl 135/4.2/100", "Hb/Hct 10.2/31", "Ca/P 10.2/4", "pCO2/pO2/HCO3 28/95/12",
    "BUN/Cr 45/1.8, Na/K 118/2.1", "Na/K/Cl 138/4/98",
])
def test_lab_ratios_are_not_dates(text):
    assert phi_labels(text) == []


@pytest.mark.parametrize("text", [
    "2015/03/12", "2015-3-12", "2015.3.12", "104/3/12", "115.12.27", "104年3月12日出生", "98 年 3 月 5 日",
])
def test_dates_are_not_identifiers(text):
    assert phi_labels(text) == []


def test_a_date_does_not_hide_other_identifiers():
    assert phi_labels("2026/12/01 住院，病歷號 1234567，電話 0912-345-678，12 床") == ["病歷號", "電話", "床號"]


# ---- 存讀檔與簡報改版 ----
# ---- 存讀檔與簡報改版 ----

OLD = ["Intro slide with enough words here", "Potassium 2.1 chloride 80 bicarbonate 38", "Final diagnosis page with words"]


def test_round_trip(tmp_path):
    path = store_path(tmp_path, "Case")
    assert path == tmp_path / "病例提問" / "Case.json"
    p = point(page_print="abc", warnings=["第 1 頁已出現「X」"], stale="第 2 頁內容已改")
    save_points(path, "Case", "h1", [p], NOW)
    got, warning = load_points(path, "Case", "h1", OLD)
    assert warning == "" and got == [CasePoint(**{**p.__dict__, "stale": ""})]  # 待重核是讀檔時判斷的，不存
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == 1 and saved["deck"] == "Case" and saved["approved_at"] == "2026-12-27T08:00:00"
    assert [f.name for f in path.parent.iterdir()] == ["Case.json"]  # 沒有留下暫存檔


@pytest.mark.parametrize("new,stale", [
    (OLD[:2] + ["Final diagnosis page, reworded a lot"], ""),                       # 別頁改了，照用
    ([OLD[0], "Potassium 2.4 chloride 80 bicarbonate 38", OLD[2]], "第 2 頁內容已改"),
    ([OLD[0], "A new slide was inserted at this place", OLD[1], OLD[2]], "第 2 頁內容已改，可能移到第 3 頁"),
    ([OLD[0], "Replaced by something else here", OLD[1], OLD[1]], "第 2 頁內容已改"),  # 有兩頁一樣：不猜
    ([OLD[0]], "簡報改版後沒有第 2 頁"),
    ([OLD[1]], "簡報改版後沒有第 2 頁，可能移到第 1 頁"),
    (["Gitelman case intro with enough words"] + OLD[1:], "第 1 頁已出現「Gitelman」"),  # 核准時沒看過的警示
])
def test_revised_deck_needs_recheck(tmp_path, new, stale):
    path = store_path(tmp_path, "Case")
    save_points(path, "Case", "h1", [point(page_print=page_print(OLD[1]))], NOW)
    assert load_points(path, "Case", "h1", new)[0][0].stale == ""      # 同一個版本不檢查
    assert load_points(path, "Case", "h2", new)[0][0].stale == stale


def test_image_page_always_needs_recheck_after_revision(tmp_path):
    assert page_print("Lab") == "" and page_print("字 " * 19) == "" and page_print("字 " * 20) != ""
    path = store_path(tmp_path, "Case")
    save_points(path, "Case", "h1", [point(page_print=page_print("Lab"))], NOW)
    pages = [OLD[0], "Lab", OLD[2]]
    assert load_points(path, "Case", "h1", pages)[0][0].stale == ""
    assert load_points(path, "Case", "h2", pages)[0][0].stale == "第 2 頁以圖片為主，簡報改版後要重核"


def test_accepted_warning_does_not_make_it_stale(tmp_path):
    path = store_path(tmp_path, "Case")
    seen = point(page_print=page_print(OLD[1]), warnings=["第 1 頁已出現「Gitelman」"])
    save_points(path, "Case", "h1", [seen], NOW)
    pages = ["Gitelman case intro with enough words", OLD[1], "Another ending for this case"]
    assert load_points(path, "Case", "h2", pages)[0][0].stale == ""


@pytest.mark.parametrize("content", [
    b"{", b"[]", b"\xff\xfe\x00", b'{"points": [{"page": 2}]}', b'{"points": 3}',
    b'{"content_hash": "h1", "points": [{"id": "a", "page": 2, "stage": "nope", "question": "q"}]}',
])
def test_broken_file_is_treated_as_no_points(tmp_path, content):
    path = store_path(tmp_path, "Case")
    path.parent.mkdir()
    path.write_bytes(content)
    assert load_points(path, "Case", "h1", OLD) == ([], "病例提問檔讀不到，這次當作沒有提問：Case.json")


def test_missing_file_is_simply_no_points(tmp_path):
    assert load_points(store_path(tmp_path, "Case"), "Case", "h1", OLD) == ([], "")
