"""遮蔽表：哪些字換成代號、怎麼比對。人名與號碼都是虛構的。"""
import pytest

from xiaoshen.case_points import phi_labels
from xiaoshen.masking import DeckMask, clean_names, guess_names
from xiaoshen.phi import find_phi


def test_rule_hits_become_codes_and_the_same_number_keeps_one_code():
    m = DeckMask()
    assert m.apply("病歷號：1234567，住 12 床，電話 0912-345-678，A123456789") == \
        "病歷號：〔病歷號1〕，住 〔床號1〕，電話 〔電話1〕，〔身分證1〕"
    assert m.apply("編號 1234567；12床；0912345678；a123456789") == "編號 〔病歷號1〕；〔床號1〕；〔電話1〕；〔身分證1〕"
    assert m.apply("病歷號 7654321") == "病歷號 〔病歷號2〕"


def test_a_short_bed_number_does_not_touch_other_numbers():
    m = DeckMask()
    assert m.apply("2床 和 12床") == "〔床號1〕 和 〔床號2〕"
    assert m.apply("這床是 191，Plt 191") == "這〔床號3〕，Plt 191"


def test_a_landline_is_listed_once():
    m = DeckMask()
    assert [(i.text, i.kind) for i in m.items(["家長電話 05-2765041"])] == [("05-2765041", "phone")]


@pytest.mark.parametrize("text", ["王小明", "王 小 明", "王小\n明", "王\n 小明"])
def test_names_are_found_across_spaces_and_line_breaks(text):
    assert DeckMask(names=["王小明"]).apply(f"個案{text}，8 歲") == "個案病人A，8 歲"


def test_english_names_match_whole_words_in_any_case():
    m = DeckMask(names=["Lin", "Wang Xiaoming"])
    assert m.apply("LIN: linear IgA; wang  XIAOMING; Wang\nXiaoming; Lin's") == \
        "病人B: linear IgA; 病人A; 病人A; 病人B's"


def test_short_form_shares_the_code_and_other_people_do_not():
    m = DeckMask(names=["小明", "王小明", "李大華"])
    assert m.apply("王小明和小明是同一人，李大華不是") == "病人A和病人A是同一人，病人B不是"
    m = DeckMask(names=["Linda Chen", "Lin"])  # 只是字母相同，不是同一個人
    assert m.apply("Linda Chen, Lin") == "病人A, 病人B"


def test_a_code_already_in_the_slides_is_skipped():
    m = DeckMask(names=["王小明"])
    m.items(["病人A 是對照組", "王小明"])
    assert m.apply("病人A 與王小明") == "病人A 與病人B"


def test_dates_and_lab_values_are_sent_as_they_are():
    text = "2026/12/01 住院，104年3月12日出生，BUN/Cr 45/1.8，Na 118，BP 120/80，體重 13 公斤"
    m = DeckMask()
    assert m.apply(text) == text and m.items([text]) == []


def test_items_list_pages_and_unticked_ones_are_sent():
    pages = ["病歷號 1234567", "12 床 1234567", "PMID 33123456"]
    m = DeckMask()
    assert [(i.text, i.kind, i.code, i.pages, i.on) for i in m.items(pages)] == [
        ("1234567", "chart", "〔病歷號1〕", [1, 2], True), ("12 床", "bed", "〔床號1〕", [2], True),
        ("33123456", "chart", "〔病歷號2〕", [3], True)]
    m.off.add(m.items(pages)[2].key)
    assert m.apply("33123456 和 1234567") == "33123456 和 〔病歷號1〕"
    assert [i.on for i in m.items(pages)] == [True, True, False]


def test_codes_stay_the_same_when_new_items_turn_up_and_after_saving():
    m = DeckMask(names=["王小明"])
    m.items(["1234567"])
    m.items(["7654321", "1234567"])  # 圖片文字晚一點才到，排在前面
    again = DeckMask.from_dict(m.to_dict())
    assert again.apply("1234567 7654321 王小明") == m.apply("1234567 7654321 王小明") == "〔病歷號1〕 〔病歷號2〕 病人A"


def test_masking_twice_changes_nothing():
    m = DeckMask(names=["王小明"])
    once = m.apply("王小明 12 床 病歷號 1234567")
    assert m.apply(once) == once


def test_codes_are_not_identifiers():
    text = "〔床號1〕的病人A，〔病歷號12〕、〔電話1〕、〔身分證1〕"
    assert find_phi(text) == [] and phi_labels(text) == []
    assert find_phi("〔床號1〕 12 床") == ["12 床"]


def test_guess_names_from_labelled_fields():
    assert guess_names(["姓名：王小明  病歷號 1234567", "Name: Wang Xiaoming\nAge 8", "姓名\n李大華\n性別 男", "姓名：王小明"]) == \
        ["王小明", "Wang Xiaoming", "李大華"]
    assert guess_names(["姓名 病歷號 年齡", "Name of drug: furosemide", "Drug name: Captopril", "病人姓名：王○明", "診斷：低血鉀"]) == []


def test_clean_names_splits_and_refuses_single_characters():
    assert clean_names(["王小明、小明", " Wang  Xiaoming ,李大華", "", "小明"]) == ["王小明", "小明", "Wang Xiaoming", "李大華"]
    for bad in ("王", "A"):
        with pytest.raises(ValueError, match="姓名至少要兩個字"):
            clean_names([bad])
