import asyncio
import threading

import pymupdf
import pytest

from xiaoshen.slide_ocr import OCR_MARK, SlideReader, image_heavy_pages, read_key, watch


@pytest.fixture
def image_deck(tmp_path):
    """3 頁：第 1 頁純文字、第 2 頁一張圖＋短標題（以圖片為主）、第 3 頁有圖但文字很多。"""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 30), 0)
    pix.set_rect(pix.irect, (200, 30, 30))
    png = pix.tobytes("png")
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 72), "Plain text slide " * 20)
    p = doc.new_page()
    p.insert_text((72, 72), "An Example")
    p.insert_image(pymupdf.Rect(72, 100, 400, 400), stream=png)
    p = doc.new_page()
    for k in range(12):
        p.insert_text((72, 72 + k * 16), f"Line {k}: lots of words on this slide")
    p.insert_image(pymupdf.Rect(72, 300, 200, 400), stream=png)
    path = tmp_path / "簡報" / "Img.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


def test_image_heavy_pages(image_deck):
    from xiaoshen.deck import Deck

    assert image_heavy_pages(Deck(image_deck)) == [1]  # 0-based：第 2 頁


class FakeTranscriber:
    def __init__(self, text="pH 7.299  PCO2 42.5  HCO3 20.4", fail=False):
        self.text, self.fail, self.calls = text, fail, []

    def __call__(self, png: bytes) -> str:
        self.calls.append(len(png))
        if self.fail:
            raise RuntimeError("503")
        return self.text


def test_reader_transcribes_and_caches(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    st.ocr_confirmed.add(st.deck.content_hash)
    tr = FakeTranscriber()
    reader = SlideReader(st, tr, tmp_path / "ocr")
    reader.run_once()
    assert st.page_ocr == {1: "pH 7.299  PCO2 42.5  HCO3 20.4"} and len(tr.calls) == 1
    assert st.ocr_progress == {"done": 1, "total": 1}
    # 重開同一份簡報：用快取，不再呼叫
    st.open_deck(image_deck)
    tr2 = FakeTranscriber("different")
    SlideReader(st, tr2, tmp_path / "ocr").run_once()
    assert tr2.calls == [] and st.page_ocr[1].startswith("pH 7.299")


def test_reader_failure_skips_page(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    st.ocr_confirmed.add(st.deck.content_hash)
    SlideReader(st, FakeTranscriber(fail=True), tmp_path / "ocr").run_once()
    assert st.page_ocr == {} and st.ocr_progress == {"done": 0, "total": 1, "failed": 1}


def test_reader_discards_result_if_deck_changed(state_factory, image_deck, make_pdf, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    st.ocr_confirmed.add(st.deck.content_hash)
    other = make_pdf(["Other deck"], folder=st.config.folder("簡報"), name="Other.pdf")
    gate = threading.Event()

    def slow(png):
        st.open_deck(other)  # 抄錄途中換了簡報
        return "stale"

    SlideReader(st, slow, tmp_path / "ocr").run_once()
    assert st.page_ocr == {}


def test_deck_sources_include_ocr_text(state_factory, image_deck, tmp_path):
    from fakes import FakeLLM
    from xiaoshen.jobs import JobRunner
    from xiaoshen.library import Library

    st = state_factory()
    st.open_deck(image_deck)
    st.page_ocr = {1: "pH 7.299 PCO2 42.5 HCO3 20.4 BE -5.8"}
    jr = JobRunner(st, FakeLLM({}), st.config, Library(st.config.folder("參考資料")))
    pages = jr.sources("deck", [])[0][1]
    assert OCR_MARK in pages[1] and "HCO3 20.4" in pages[1] and OCR_MARK not in pages[0]
    st.page = 1
    assert "HCO3 20.4" in jr.sources("page", [])[0][1][1]


# ---- 新簡報的圖片先問主持人，確認後才送出 ----

def test_new_deck_images_wait_for_confirmation(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    tr = FakeTranscriber()
    reader = SlideReader(st, tr, tmp_path / "ocr")
    reader.run_once()
    assert tr.calls == [] and st.ocr_confirm == {"pages": [2]} and st.page_ocr == {}
    before = read_key(st)
    assert st.confirm_ocr(st.deck_version) and st.ocr_confirm is None
    assert read_key(st) != before
    reader.run_once()
    assert len(tr.calls) == 1 and 1 in st.page_ocr


def test_confirmation_is_remembered_even_if_reading_failed(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    reader = SlideReader(st, FakeTranscriber(fail=True), tmp_path / "ocr")
    reader.run_once()
    st.confirm_ocr(st.deck_version)
    reader.run_once()
    again = state_factory()  # 重新啟動程式
    again.open_deck(image_deck)
    tr = FakeTranscriber()
    SlideReader(again, tr, tmp_path / "ocr").run_once()
    assert again.ocr_confirm is None and len(tr.calls) == 1


def test_confirming_an_old_screen_does_not_confirm_the_new_deck(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    reader = SlideReader(st, FakeTranscriber(), tmp_path / "ocr")
    reader.run_once()
    old = st.deck_version
    st.open_deck(image_deck)  # 換了簡報（版本不同）
    reader.run_once()
    assert st.confirm_ocr(old) is False and st.ocr_confirm == {"pages": [2]}


def test_confirming_while_the_deck_is_being_swapped(state_factory, image_deck, make_pdf):
    """換簡報換到一半時按下舊畫面的［辨識圖片］：不能算成同意送出新的那一份。"""
    st = state_factory()
    st.open_deck(image_deck)
    st.ocr_confirm = {"pages": [2]}
    old, got, new_version = st.deck_version, [], st._new_version
    t = threading.Thread(target=lambda: got.append(st.confirm_ocr(old)))

    def swapping(path):
        t.start()
        t.join(0.3)
        new_version(path)

    st._new_version = swapping
    st.open_deck(make_pdf(["other deck"], folder=st.config.folder("簡報"), name="Other.pdf"))
    t.join(5)
    assert got == [False] and st.deck.content_hash not in st.ocr_confirmed


def test_deck_without_images_never_asks(state_factory, make_pdf, tmp_path):
    st = state_factory()
    st.open_deck(make_pdf(["text only " * 5], folder=st.config.folder("簡報"), name="T.pdf"))
    SlideReader(st, FakeTranscriber(), tmp_path / "ocr").run_once()
    assert st.ocr_confirm is None and st.ocr_progress == {"done": 0, "total": 0}


def test_reload_asks_again(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    SlideReader(st, FakeTranscriber(), tmp_path / "ocr").run_once()
    st.reload_deck()
    assert st.ocr_confirm is None  # 等下一次檢查再問，不沿用舊版本的頁碼


def test_temporary_deck_is_never_confirmed_or_read(state_factory, image_deck, make_pdf, tmp_path):
    """播 OE／摘要簡報時：不問、不送，也不能把確認記到臨時簡報上；回來後照樣可以確認。"""
    st = state_factory()
    st.open_deck(image_deck)
    tr = FakeTranscriber()
    reader = SlideReader(st, tr, tmp_path / "ocr")
    reader.run_once()
    st.play_summary(image_deck, kind="oe")
    assert read_key(st) is None and st.snapshot("host")["ocr_confirm"] is None
    assert st.confirm_ocr(st.deck_version) is False
    reader.run_once()
    assert tr.calls == []
    st.stop_presenting()
    assert st.snapshot("host")["ocr_confirm"] == {"pages": [2]}
    assert "ocr_confirm" not in st.snapshot("display")
    assert st.confirm_ocr(st.deck_version) is True


def test_watch_reads_after_confirmation(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)
    tr = FakeTranscriber()

    async def scenario():
        task = asyncio.create_task(watch(st, SlideReader(st, tr, tmp_path / "ocr"), seconds=0.01))
        for _ in range(300):
            await asyncio.sleep(0.01)
            if st.ocr_confirm:
                break
        assert tr.calls == []
        st.confirm_ocr(st.deck_version)
        for _ in range(300):
            await asyncio.sleep(0.01)
            if st.page_ocr:
                break
        task.cancel()

    asyncio.run(scenario())
    assert len(tr.calls) == 1 and 1 in st.page_ocr


def test_watch_reports_a_failure_and_keeps_going(state_factory, image_deck, tmp_path):
    st = state_factory()
    st.open_deck(image_deck)

    class Broken:
        calls = 0

        def run_once(self):
            self.calls += 1
            raise RuntimeError("boom")

    broken = Broken()

    async def scenario():
        task = asyncio.create_task(watch(st, broken, seconds=0.01))
        await asyncio.sleep(0.1)
        st.reload_deck()
        for _ in range(300):
            await asyncio.sleep(0.01)
            if broken.calls >= 2:
                break
        task.cancel()

    asyncio.run(scenario())
    assert broken.calls == 2 and st.warnings == ["投影片圖片辨識失敗：boom"] * 2
