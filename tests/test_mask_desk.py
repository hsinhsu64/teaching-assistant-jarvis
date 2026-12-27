"""主持人確認遮蔽表：沒確認不送、存在本機、舊畫面不算。病例全部虛構。"""
import json
import os
from datetime import datetime, timedelta

import pymupdf
import pytest
from fastapi.testclient import TestClient

from xiaoshen import eventlog
from xiaoshen.mask_desk import NOT_CONFIRMED, MaskDesk, MaskNotConfirmed
from xiaoshen.server import Hub, create_control_app

PAGES = ["個案 王小明 病歷號 1234567", "12 床 K 2.1 2026/12/01", "小明 診斷 Bartter"]


@pytest.fixture
def make_zh_pdf():
    def _make(path, pages):
        doc = pymupdf.open()
        for text in pages:
            doc.new_page().insert_text((72, 72), text, fontname="china-t")
        doc.save(path)
        doc.close()
        return path
    return _make


@pytest.fixture
def st(state_factory, make_zh_pdf, tmp_path):
    s = state_factory()
    s.masks.store = tmp_path / "private"
    s.open_deck(make_zh_pdf(s.config.folder("簡報") / "Case.pdf", PAGES))
    return s


def key(s):
    return s.answer_deck.content_hash


def test_nothing_is_readable_before_confirmation(st):
    assert not st.masks.confirmed()
    with pytest.raises(MaskNotConfirmed, match=NOT_CONFIRMED):
        st.masks.pages()
    st.masks.confirm(key(st), ["王小明、小明"], [])
    text = "\n".join(st.masks.pages())
    assert "病人A" in text and "〔病歷號1〕" in text and "〔床號1〕" in text and "2026/12/01" in text
    assert not any(x in text for x in ("王小明", "小明", "1234567", "12 床"))


def test_no_deck_has_no_pages(state_factory):
    s = state_factory()
    assert s.masks.pages() == [] and s.masks.host_view() is None and s.masks.summary() is None
    assert s.masks.text("王小明") == "王小明"


def test_confirming_an_old_screen_is_refused(st, make_zh_pdf):
    old = key(st)
    st.open_deck(make_zh_pdf(st.config.folder("簡報") / "Other.pdf", ["李大華 7654321"]))
    with pytest.raises(LookupError):
        st.masks.confirm(old, ["王小明"], [])
    assert not st.masks.confirmed()


def test_bad_name_confirms_nothing(st):
    with pytest.raises(ValueError, match="姓名至少要兩個字"):
        st.masks.confirm(key(st), ["王"], [])
    assert not st.masks.confirmed()


def test_remembered_after_restart_but_a_changed_deck_asks_again(st, state_factory, make_zh_pdf, tmp_path):
    items = st.masks.host_view()["items"]
    bed = next(i for i in items if i["text"] == "12 床")
    st.masks.confirm(key(st), ["王小明"], [bed["key"]])

    again = state_factory()
    again.masks.store = tmp_path / "private"
    path = again.config.folder("簡報") / "Case.pdf"
    again.open_deck(path)
    assert again.masks.confirmed()
    assert "病人A" in again.masks.pages()[0] and "12 床" in again.masks.pages()[1]  # 取消勾選的照原文

    path.unlink()
    make_zh_pdf(path, [*PAGES, "追蹤 王小明"])
    again.open_deck(path)
    view = again.masks.host_view()
    assert not again.masks.confirmed() and view["confirmed"] is False
    assert view["names"] == ["王小明"]  # 上一版填過的先帶進來
    assert next(i for i in view["items"] if i["text"] == "12 床")["on"] is False


def test_image_text_that_arrives_later_is_masked_without_asking(st):
    st.masks.confirm(key(st), ["王小明"], [])
    before = st.masks.pages()[0]
    st.page_ocr = {0: "檢驗報告 7654321 王 小明"}
    page = st.masks.pages()[0]
    assert "7654321" not in page and "小明" not in page and "〔病歷號2〕" in page
    assert page.startswith(before)


def test_text_masks_names_in_questions(st):
    assert st.masks.text("王小明的低血鉀") == "王小明的低血鉀"  # 還沒填姓名
    st.masks.confirm(key(st), ["王小明"], [])
    assert st.masks.text("王小明的低血鉀") == "病人A的低血鉀"


def test_view_lists_items_and_suggests_labelled_names(st, make_zh_pdf):
    view = st.masks.host_view()
    assert [(i["text"], i["label"], i["code"], i["pages"], i["on"]) for i in view["items"]] == [
        ("1234567", "病歷號", "〔病歷號1〕", [1], True), ("12 床", "床號", "〔床號1〕", [2], True)]
    assert view["names"] == []
    st.open_deck(make_zh_pdf(st.config.folder("簡報") / "F.pdf", ["姓名：李大華"]))
    assert st.masks.host_view()["names"] == ["李大華"]


def test_preview_uses_what_is_typed_and_changes_nothing(st):
    pages = st.masks.preview(key(st), ["王小明"], [])
    assert "病人A" in pages[0]
    assert not st.masks.confirmed() and st.masks.text("王小明") == "王小明"


def test_saved_file_is_private_and_removed_after_30_days_unused(st, tmp_path):
    st.masks.confirm(key(st), ["王小明"], [])
    [f] = (tmp_path / "private").glob("*.json")
    assert json.loads(f.read_text(encoding="utf-8"))["names"] == ["王小明"]
    assert not list(st.config.data_root.rglob("*.json"))
    now = datetime.now()
    st.masks.cleanup(now + timedelta(days=29))
    assert f.exists()
    st.masks.cleanup(now + timedelta(days=31))
    assert not f.exists()


def test_opening_counts_as_use(st, state_factory, tmp_path):
    st.masks.confirm(key(st), ["王小明"], [])
    [f] = (tmp_path / "private").glob("*.json")
    old = (datetime.now() - timedelta(days=40)).timestamp()
    os.utime(f, (old, old))
    again = state_factory()
    again.masks.store = tmp_path / "private"
    again.open_deck(again.config.folder("簡報") / "Case.pdf")
    assert again.masks.confirmed()
    again.masks.cleanup(datetime.now())
    assert f.exists()


def test_broken_file_just_asks_again(st, state_factory, tmp_path):
    st.masks.confirm(key(st), ["王小明"], [])
    [f] = (tmp_path / "private").glob("*.json")
    f.write_text("{壞掉", encoding="utf-8")
    again = state_factory()
    again.masks.store = tmp_path / "private"
    again.open_deck(again.config.folder("簡報") / "Case.pdf")
    assert not again.masks.confirmed()


def test_unwritable_store_still_works_this_time(st, tmp_path):
    (tmp_path / "private").write_text("not a folder", encoding="utf-8")
    st.masks.confirm(key(st), ["王小明"], [])
    assert st.masks.confirmed() and any("遮蔽" in w for w in st.warnings)


# ---- API 與快照 ----

def test_api_confirm_flow_and_no_originals_in_snapshot_or_log(st, tmp_path):
    eventlog.configure(tmp_path / "logs")
    client = TestClient(create_control_app(st, Hub()))
    view = client.get("/api/deck-mask").json()
    assert view["confirmed"] is False and [i["text"] for i in view["items"]] == ["1234567", "12 床"]
    body = {"key": view["key"], "names": ["王小明"], "off": []}
    assert "病人A" in client.post("/api/deck-mask/preview", json=body).json()["pages"][0]
    assert client.post("/api/deck-mask", json=body | {"names": ["王"]}).json() == {"ok": False, "message": "姓名至少要兩個字"}
    assert client.post("/api/deck-mask", json=body | {"key": "old"}).json()["ok"] is False
    assert client.post("/api/deck-mask", json=body).json() == {"ok": True, "message": ""}
    snap = client.get("/api/state?audience=host").json()
    assert snap["deck_mask"] == {"key": view["key"], "confirmed": True, "rev": 1, "count": 3}
    assert "deck_mask" not in client.get("/api/state?audience=display").json()
    for text in [json.dumps(snap, ensure_ascii=False), *(f.read_text(encoding="utf-8") for f in (tmp_path / "logs").glob("*"))]:
        assert "王小明" not in text and "1234567" not in text


def test_api_without_a_deck(state_factory):
    client = TestClient(create_control_app(state_factory(), Hub()))
    assert client.get("/api/deck-mask").json() is None


def test_real_confirmation_is_what_these_tests_run(st):
    assert MaskDesk.confirmed(st.masks) is False
