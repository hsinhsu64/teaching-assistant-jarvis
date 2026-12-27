"""病例討論：主持人準備提問（草稿、核准、載入）。病例都是虛構的。"""
import json
from datetime import datetime

import pytest
from fakes import case_point

from xiaoshen.case_points import page_print, save_points, store_path


@pytest.fixture
def desk(state):
    """打開開關；簡報 D 共 3 頁，題庫第 2 頁有一題。"""
    state.cases.set_enabled(True)
    return state.cases


def approve_page(desk, page, stage="differential", **fields):
    pid = desk.add_draft(page, stage)
    desk.update_draft(pid, **{"question": "請寫下前 3 個鑑別診斷", **fields})
    assert desk.approve() == []
    return pid


def test_off_by_default_and_silent(state):
    assert state.cases.enabled is False
    assert state.snapshot("host")["cases"] == {"enabled": False}
    assert "cases" not in state.snapshot("display")
    d = state.cases
    for action in (lambda: d.add_draft(1, "summary"), lambda: d.update_draft("x", question="q"), lambda: d.remove_draft("x"),
                   d.edit_approved, d.approve, lambda: d.put_drafts([], [])):
        with pytest.raises(RuntimeError, match="病例討論沒有打開"):
            action()


def test_approve_then_reopen_deck_loads_points(state, desk):
    approve_page(desk, 3, answer_terms=["Case 3"])
    assert desk.drafts == [] and [p.page for p in desk.points] == [3]
    desk.set_enabled(False)
    assert desk.points == []
    desk.set_enabled(True)
    assert desk.points[0].question == "請寫下前 3 個鑑別診斷"
    assert desk.points[0].warnings == ["第 3 頁已出現「Case 3」"]  # 看過的警示存下來
    assert desk.points[0].stale == ""


def test_points_are_sorted_by_page(state, desk):
    for page in (3, 1):
        desk.update_draft(desk.add_draft(page, "plan"), question=f"第 {page} 頁怎麼處理？")
    assert desk.approve() == [] and [p.page for p in desk.points] == [1, 3]


def test_failed_approval_keeps_drafts_and_old_points(state, desk):
    approve_page(desk, 3)
    path = store_path(state.config.folder("題庫"), "D")
    before = path.read_bytes()
    desk.edit_approved()
    desk.update_draft(desk.drafts[0].id, question="  ")
    assert desk.approve() == ["第 3 頁的提問是空的"]
    assert len(desk.drafts) == 1 and [p.question for p in desk.points] == ["請寫下前 3 個鑑別診斷"]
    assert path.read_bytes() == before


def test_approving_nothing_is_refused(state, desk):
    approve_page(desk, 3)
    assert desk.approve() == ["還沒有提問可以核准"]  # 沒有草稿時誤按：不能把已核准的清空
    assert [p.page for p in desk.points] == [3]


def test_save_failure_keeps_drafts(state, desk, monkeypatch):
    import xiaoshen.case_desk as mod

    def full(*a, **k):
        raise OSError("磁碟已滿")

    monkeypatch.setattr(mod, "save_points", full)
    desk.update_draft(desk.add_draft(1, "summary"), question="請摘要這位病人")
    assert desk.approve() == ["存檔失敗：磁碟已滿"]
    assert len(desk.drafts) == 1 and desk.points == []


def test_editing_a_copy_does_not_touch_the_approved_one(state, desk):
    approve_page(desk, 3)
    desk.edit_approved()
    desk.update_draft(desk.drafts[0].id, question="改過的問題", followups=["新的追問？"])
    assert desk.points[0].question == "請寫下前 3 個鑑別診斷" and desk.points[0].followups == []
    assert desk.approve() == [] and desk.points[0].question == "改過的問題"


def test_adding_to_an_approved_set_starts_from_that_set(state, desk):
    """核准是一次換掉整份：直接新增一個再核准，原本核准的不能因此不見。"""
    approve_page(desk, 3)
    pid = desk.add_draft(1, "summary")
    assert [p.page for p in desk.drafts] == [3, 1]
    desk.update_draft(pid, question="請摘要這位病人")
    assert desk.approve() == [] and [p.page for p in desk.points] == [1, 3]


def test_editing_approved_does_not_overwrite_drafts(state, desk):
    approve_page(desk, 3)
    desk.add_draft(1, "summary")
    with pytest.raises(RuntimeError, match="還有沒核准的草稿"):
        desk.edit_approved()


def test_approval_stops_when_a_new_leak_shows_up(state, desk):
    """老師看過草稿之後圖片才辨識完，裡面有答案：先給老師看到，再按一次才核准。"""
    desk.put_drafts([case_point(page=2)], [])
    state.page_ocr = {0: "Gitelman 基因檢測"}
    assert desk.approve() == ["第 2 頁有新的透露警示，看過後再按一次核准"]
    assert desk.points == [] and desk.drafts[0].warnings == ["第 1 頁已出現「Gitelman」"]
    assert desk.approve() == [] and desk.points[0].warnings == ["第 1 頁已出現「Gitelman」"]


def test_rechecking_a_stale_point(state, desk):
    approve_page(desk, 3)
    desk.points[0].stale = "第 3 頁內容已改，可能移到第 1 頁"
    desk.edit_approved()
    assert desk.drafts[0].stale == "第 3 頁內容已改，可能移到第 1 頁"  # 草稿上看得到為什麼要重核
    desk.update_draft(desk.drafts[0].id, page=1)
    assert desk.drafts[0].stale == ""
    assert desk.approve() == [] and desk.points[0].stale == "" and desk.points[0].page_print == page_print("Case 1 " * 5)


def test_turning_off_and_on_keeps_unapproved_drafts(state, desk):
    desk.add_draft(1, "summary")
    desk.set_enabled(False)
    assert state.snapshot("host")["cases"] == {"enabled": False}
    desk.set_enabled(True)
    assert len(desk.drafts) == 1


def test_draft_fields_are_checked(state, desk):
    pid = desk.add_draft(1, "summary")
    desk.update_draft(pid, page=2, stage="analysis", key_points=[{"text": "尿氯低", "page": 3, "quote": "urine chloride 8"}, {"text": "  "}],
                      followups=["一？", " "], answer_terms=[" Case 1 ", ""])
    p = desk.drafts[0]
    assert (p.page, p.stage, p.followups, p.answer_terms) == (2, "analysis", ["一？"], ["Case 1"])
    assert [(k.text, k.page, k.quote) for k in p.key_points] == [("尿氯低", 3, "urine chloride 8")]
    assert p.warnings == ["第 1 頁已出現「Case 1」"]  # 改了就重新檢查
    with pytest.raises(ValueError):
        desk.update_draft(pid, stage="nope")
    with pytest.raises(ValueError):
        desk.add_draft(1, "nope")
    with pytest.raises(LookupError):
        desk.update_draft("missing", question="q")
    with pytest.raises(LookupError):
        desk.remove_draft("missing")
    desk.remove_draft(pid)
    assert desk.drafts == []


def test_put_drafts_replaces_and_checks_leaks(state, desk):
    state.page_ocr = {0: "Gitelman 基因檢測"}  # 圖片辨識的字也要查
    desk.put_drafts([case_point(page=2)], ["要求 3–5 個提問，通過核對 1 個"])
    assert desk.drafts[0].warnings == ["第 1 頁已出現「Gitelman」"]
    assert desk.notes == ["要求 3–5 個提問，通過核對 1 個"]
    desk.put_drafts([], [])
    assert desk.drafts == [] and desk.notes == []


def test_current_point_only_on_its_page_and_not_stale(state, desk, make_pdf):
    approve_page(desk, 3)
    assert desk.current_point() is None
    state.goto(2)
    assert desk.current_point() is desk.points[0]
    state.play_summary(make_pdf(["a", "b", "c"], name="OE.pdf"), kind="oe")
    state.goto(2)
    assert desk.current_point() is None  # 臨時簡報的第 3 頁不是病例簡報的第 3 頁
    state.stop_presenting()
    assert desk.current_point() is desk.points[0]
    desk.points[0].stale = "第 3 頁內容已改"
    assert desk.current_point() is None


def test_switching_deck_drops_drafts_and_loads_that_decks_points(state, desk, make_pdf):
    approve_page(desk, 3)
    desk.add_draft(1, "summary")
    other = make_pdf(["Other 1", "Other 2"], folder=state.config.folder("簡報"), name="Other.pdf")
    first = state.deck.path
    state.open_deck(other)
    assert desk.points == [] and desk.drafts == [] and desk.notes == []
    state.open_deck(first)
    assert [p.page for p in desk.points] == [3]


def test_reload_keeps_drafts_and_rechecks(state, desk, make_pdf):
    pid = desk.add_draft(2, "analysis")
    desk.update_draft(pid, question="為什麼？", answer_terms=["Gitelman"])
    desk.points = [case_point(page=3, page_print=page_print("Case 3 " * 5))]
    save_points(store_path(state.config.folder("題庫"), "D"), "D", "old", desk.points, datetime(2026, 12, 27))
    assert desk.drafts[0].warnings == []
    make_pdf(["Gitelman " * 5, "Case 2 " * 5, "Totally different " * 5], folder=state.config.folder("簡報"), name="D.pdf")
    state.reload_deck()
    assert [p.id for p in desk.drafts] == [pid] and desk.drafts[0].warnings == ["第 1 頁已出現「Gitelman」"]
    assert desk.points[0].stale == "第 3 頁內容已改"


def test_broken_file_warns_but_deck_opens(state, desk):
    path = store_path(state.config.folder("題庫"), "D")
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    state.open_deck(state.deck.path)
    assert state.deck is not None and desk.points == []
    assert state.warnings == ["病例提問檔讀不到，這次當作沒有提問：D.json"]


def test_enabling_without_a_deck_works(state_factory):
    st = state_factory()
    st.cases.set_enabled(True)
    assert st.cases.points == [] and st.cases.current_point() is None
    with pytest.raises(RuntimeError, match="目前沒有開啟簡報"):
        st.cases.add_draft(1, "summary")
    assert st.cases.approve() == ["還沒有提問可以核准"]


def test_host_view_lists_everything_the_host_needs(state, desk):
    approve_page(desk, 3)
    desk.put_drafts([case_point(page=2)], [])
    view = state.snapshot("host")["cases"]
    json.dumps(view)  # 要能送到畫面
    assert view["enabled"] is True and view["job"] is None and view["notes"] == [] and view["current"] is None
    assert view["points"][0]["stage_label"] == "鑑別診斷" and view["points"][0]["stale"] == "" and not view["points"][0]["bank"]
    assert view["drafts"][0]["bank"] is True  # 第 2 頁在題庫也有題目：會先自動派題
    state.goto(2)
    assert state.snapshot("host")["cases"]["current"] == desk.points[0].id
    assert "cases" not in state.snapshot("display")


def test_deck_texts_include_slide_image_text(state):
    state.page_ocr = {1: "pH 7.52"}
    texts = state.deck_texts()
    assert len(texts) == 3 and texts[1].endswith("\n[圖片辨識]\npH 7.52") and "[圖片辨識]" not in texts[0]


# ---- 現場：發出、結束（學員口頭回答，程式不收回覆） ----


@pytest.fixture
def live(state, desk):
    """核准第 1 與第 3 頁；停在第 1 頁，播放中。"""
    for page in (1, 3):
        desk.put_drafts([*desk.points, case_point(id=f"p{page}", page=page, answer_terms=[])], [])
        assert desk.approve() == []
    return state


def records(state):
    return sorted(state.config.folder("紀錄").glob("*_case*.json"))


def test_ask_shows_question_on_display(live):
    s = live.cases.ask()
    view = live.snapshot("display")
    assert view["drawer"] == "case" and (view["case"]["number"], view["case"]["total"]) == (1, 2)
    assert view["case"]["question"] == s.point.question and "key_points" not in view["case"]
    assert live.snapshot("host")["case"]["key_points"][0]["text"] == "尿氯低"
    assert live.cases.is_open()


def test_number_skips_stale_questions(live):
    live.cases.points[0].stale = "第 1 頁內容已改"
    live.goto(2)
    s = live.cases.ask()
    assert (s.number, s.total) == (1, 1)


def test_second_ask_is_refused(live):
    s = live.cases.ask()
    with pytest.raises(RuntimeError, match="提問進行中"):
        live.cases.ask()
    assert live.cases.session is s


def test_ask_again_after_end_starts_empty(live):
    first = live.cases.ask()
    live.cases.show_followup("氯為什麼低？")
    live.cases.end()
    second = live.cases.ask()
    assert second.id != first.id and second.shown == []


def test_ask_refusals(live, make_pdf):
    d = live.cases

    def refused(kind, match):
        before = live.drawer
        with pytest.raises(kind, match=match):
            d.ask()
        assert d.session is None and live.drawer == before

    live.goto(1)
    live.reveal()  # 第 2 頁自動派題，先收掉
    refused(LookupError, "這一頁沒有核准的提問")
    live.goto(0)
    d.points[0].stale = "第 1 頁內容已改"
    refused(LookupError, "第 1 頁內容已改")
    d.points[0].stale = ""
    run = live.start_run("single", [live.bank[("D", 2)]])
    refused(RuntimeError, "請先公布答案或收卷")
    run.close()
    live.play_summary(make_pdf(["OE"], name="OE.pdf"), kind="oe")
    refused(RuntimeError, "正在播放病例簡報時才能發出提問")
    live.stop_presenting()
    live.stop_presenting()
    refused(RuntimeError, "正在播放病例簡報時才能發出提問")
    d.set_enabled(False)
    refused(RuntimeError, "病例討論沒有打開")


def test_ask_from_the_list_turns_to_that_page(live):
    s = live.cases.ask("p3")  # 停在第 1 頁，直接發出第 3 頁那一題
    view = live.snapshot("display")
    assert (view["page"], view["drawer"], view["case"]["question"]) == (2, "case", s.point.question)
    assert s.point.page == 3 and (s.number, s.total) == (2, 2)


def test_ask_from_the_list_goes_before_the_quiz_on_that_page(live):
    live.cases.put_drafts([*live.cases.points, case_point(id="p2", page=2, answer_terms=[])], [])
    assert live.cases.approve() == []
    live.cases.ask("p2")  # 第 2 頁在題庫也有題目
    assert live.page == 1 and live.run is None and live.drawer == "case"
    live.cases.end()
    live.goto(0)
    live.goto(1)
    assert live.run_is_open()  # 題庫題沒有因此被跳過


def test_refused_ask_from_the_list_does_not_turn_the_page(live):
    d = live.cases

    def refused(kind, match, pid="p3"):
        with pytest.raises(kind, match=match):
            d.ask(pid)
        assert live.page == 0

    refused(LookupError, "找不到這個提問", pid="gone")
    d.points[1].stale = "第 3 頁內容已改"
    refused(LookupError, "第 3 頁內容已改，請重新核准")
    d.points[1].stale = ""
    run = live.start_run("single", [live.bank[("D", 2)]])
    refused(RuntimeError, "請先公布答案或收卷")
    run.close()
    d.ask("p1")
    refused(RuntimeError, "提問進行中")
    d.end()
    live.stop_presenting()
    refused(RuntimeError, "正在播放病例簡報時才能發出提問")


def test_show_and_end_need_a_question(live):
    with pytest.raises(RuntimeError, match="目前沒有"):
        live.cases.show()
    live.cases.end()  # 沒有提問時什麼都不做
    assert records(live) == []


def test_quiz_and_case_exclude_each_other(live):
    live.cases.ask()
    with pytest.raises(RuntimeError, match="提問進行中，請先結束提問"):
        live.start_run("single", [live.bank[("D", 2)]])
    live.goto(1)
    assert live.run is None and live.drawer == "case"  # 題庫題先不派
    live.cases.end()
    live.goto(0)
    live.goto(1)
    assert live.run_is_open() and live.drawer == "quiz"  # 被跳過的不算派過


def test_ask_closes_source_view_and_drops_running_summary(live):
    live.source_view = {"kind": "page", "card": 1}
    live.answer_job = {"id": "s1", "kind": "summary"}
    live.cases.ask()
    assert live.source_view is None and live.answer_job is None


def test_going_back_to_the_question_keeps_a_running_summary(live):
    live.cases.ask()
    live.answer_job, live.source_view, live.drawer = {"id": "s1", "kind": "summary"}, {"kind": "page", "card": 1}, "answer"
    live.cases.show()
    assert live.drawer == "case" and live.source_view is None  # 原文畫面會蓋住提問，要收掉
    assert live.answer_job == {"id": "s1", "kind": "summary"}  # 主持人要的文獻摘要繼續做


def test_end_stays_on_the_page_and_hides_the_drawer(live):
    live.cases.ask()
    live.goto(2)
    live.cases.end()
    assert live.page == 2 and live.drawer == "hidden" and not live.cases.is_open()
    assert live.snapshot("display")["case"] is None and live.snapshot("host")["case"] is None


def test_end_next_goes_to_page_after_the_question(live):
    live.cases.ask()
    live.goto(2)
    live.cases.end(next_page=True)
    assert live.page == 1 and live.run_is_open() and live.drawer == "quiz"  # 第 2 頁的題庫題這時才派


def test_end_next_leaves_temporary_deck_first(live, make_pdf):
    live.cases.ask()
    live.play_summary(make_pdf(["OE 1", "OE 2"], name="OE.pdf"), kind="oe")
    live.cases.end(next_page=True)
    assert live.deck.name == "D" and live.page == 1 and live.temp_kind is None and live.presenting


def test_end_next_on_last_page_stays(live):
    live.goto(2)
    live.cases.ask()
    live.cases.end(next_page=True)
    assert live.page == 2 and live.drawer == "hidden" and live.presenting


def test_stopping_the_show_switching_deck_or_turning_off_ends_and_saves(live, make_pdf):
    first = live.deck.path
    other = make_pdf(["Other"], folder=live.config.folder("簡報"), name="Other.pdf")
    for n, leave in enumerate([live.stop_presenting, lambda: live.play(other), lambda: live.open_deck(other),
                               lambda: live.cases.set_enabled(False)], start=1):
        live.play(first)
        live.goto(0)
        live.cases.ask()
        leave()
        assert not live.cases.is_open() and live.drawer == "hidden"
        assert len(records(live)) == n
        assert json.loads(records(live)[-1].read_text(encoding="utf-8"))["deck"] == "D"
    assert live.cases.session is None


def test_playing_oe_deck_keeps_question_open(live, make_pdf):
    s = live.cases.ask()
    live.play_summary(make_pdf(["OE"], name="OE.pdf"), kind="oe")
    assert live.cases.is_open() and live.cases.session is s
    live.stop_presenting()  # 收回 OE 簡報，回到病例簡報
    assert live.cases.is_open() and live.cases.session is s and records(live) == []


def test_reload_deck_keeps_running_question(live):
    s = live.cases.ask()
    live.reload_deck()
    assert live.cases.is_open() and live.cases.session is s and s.point.question == "請寫下前 3 個鑑別診斷"
    live.cases.points[0].question = "改過的問題"
    assert s.point.question == "請寫下前 3 個鑑別診斷"


def test_answer_drawer_during_question(live):
    from fakes import FakeLLM
    from xiaoshen.answering import Answer
    from xiaoshen.jobs import JobRunner
    from xiaoshen.library import Library

    jr = JobRunner(live, FakeLLM({}), live.config, Library(live.config.folder("參考資料")))

    def answer(route):
        jr._start_answer_job("j", "問題", route)
        started = live.drawer
        jr._commit_answer("j", Answer("j", "問題", route, "answered"))
        return started, live.drawer

    live.cases.ask()
    assert answer("deck") == ("case", "case") and answer("page") == ("case", "case")  # 答案可能在後面幾頁
    assert answer("openevidence") == ("working", "answer")
    live.cases.show()
    assert live.drawer == "case"
    live.show_answer()  # 主持人自己按「投影回答」
    assert live.drawer == "answer"


def test_oe_deck_waits_for_the_host_during_question(live, make_pdf):
    from fakes import FakeLLM
    from xiaoshen.answering import Answer
    from xiaoshen.jobs import JobRunner
    from xiaoshen.library import Library

    jr = JobRunner(live, FakeLLM({}), live.config, Library(live.config.folder("參考資料")))
    path = make_pdf(["OE"], name="OE.pdf")
    live.cases.ask()

    def place():
        ans = Answer("j", "q", "openevidence", "answered", oe_deck=str(path))
        jr._place_oe_deck(ans)
        return ans.oe_play

    assert place() == "oe_confirm" and live.temp_kind is None
    live.play_summary(path, kind="oe")
    assert place() == "oe_confirm"  # 已經在播 OE 簡報時，新的也等主持人按


def test_record_write_failure_only_warns(live, monkeypatch):
    import xiaoshen.case_desk as mod

    def full(*a, **k):
        raise OSError("磁碟已滿")

    monkeypatch.setattr(mod, "save_case_record", full)
    live.cases.ask()
    live.cases.end()
    assert live.warnings == ["提問紀錄寫入失敗：磁碟已滿"] and not live.cases.is_open() and live.drawer == "hidden"


# ---- 追問投影與查文獻紀錄 ----

@pytest.fixture
def talking(live):
    """提問進行中。"""
    live.cases.ask()
    return live


def test_followup_needs_clean_text_and_an_open_question(live):
    d = live.cases
    with pytest.raises(RuntimeError, match="目前沒有進行中的提問"):
        d.show_followup("氯為什麼低？")
    d.ask()
    for bad in ("", "  \n"):
        with pytest.raises(ValueError, match="追問是空的"):
            d.show_followup(bad)
    with pytest.raises(ValueError, match="120 字"):
        d.show_followup("長" * 121)
    assert d.show_followup("病歷號 1234567 的氯為什麼低？") == ["病歷號"]
    assert d.session.shown == [] and d.session.projected == []
    assert d.show_followup("氯為什麼低？") == [] and d.show_followup(" 氯為什麼低？\n") == []
    assert d.session.shown == ["氯為什麼低？"]
    d.hide_followup("氯為什麼低？")
    d.hide_followup("氯為什麼低？")  # 連按不出錯
    assert d.session.shown == [] and d.session.projected == ["氯為什麼低？"]  # 投影過的寫進紀錄
    d.end()
    with pytest.raises(RuntimeError):
        d.show_followup("還有嗎？")
    d.hide_followup("還有嗎？")


def test_showing_a_followup_brings_the_question_back(talking):
    talking.drawer, talking.source_view = "answer", {"kind": "page", "card": 1}
    talking.cases.show_followup("氯為什麼低？")
    assert talking.drawer == "case" and talking.source_view is None  # 按了投影就要看得到
    talking.drawer = "answer"
    talking.cases.hide_followup("氯為什麼低？")
    assert talking.drawer == "answer"


def test_only_shown_followups_reach_display(talking):
    talking.cases.show_followup("可以投影的")
    view = talking.snapshot("display")
    assert view["case"]["followups"] == ["可以投影的"]
    assert "哪一項檢驗最能區分" not in json.dumps(view, ensure_ascii=False, default=str)  # 預備追問還沒按投影


@pytest.fixture
def three_points(live):
    """提問中，這一題有三個參考重點。"""
    from xiaoshen.case_points import KeyPoint

    live.cases.points[0].key_points = [KeyPoint("尿氯低", 3, "urine chloride 8"), KeyPoint("血壓正常"), KeyPoint("腎素高")]
    live.cases.ask()
    return live


def test_one_press_shows_every_key_point(three_points):
    """發出提問之後隨時可以按，不必先停止什麼；一次全部投影、一次全部收回。"""
    d = three_points.cases
    points = lambda: three_points.snapshot("display")["case"]["points"]
    assert points() == [] and "尿氯低" not in json.dumps(three_points.snapshot("display"), ensure_ascii=False, default=str)
    d.show_key_points(True)
    d.show_key_points(True)  # 連按不出錯
    assert points() == ["尿氯低", "血壓正常", "腎素高"]
    assert "urine chloride" not in json.dumps(three_points.snapshot("display"), ensure_ascii=False, default=str)
    assert three_points.snapshot("host")["case"]["points_shown"] is True
    d.show_key_points(False)
    assert points() == [] and three_points.snapshot("host")["case"]["points_shown"] is False
    d.end()
    with pytest.raises(RuntimeError, match="目前沒有進行中的提問"):
        d.show_key_points(True)
    saved = json.loads(records(three_points)[0].read_text(encoding="utf-8"))
    assert saved["key_points"] == ["尿氯低", "血壓正常", "腎素高"]  # 投影過的寫進紀錄，收回的也算


def test_question_without_key_points_has_nothing_to_show(live):
    live.cases.points[0].key_points = []
    live.cases.ask()
    with pytest.raises(LookupError, match="這一題沒有參考重點"):
        live.cases.show_key_points(True)
    assert live.cases.session.points_shown is False


def test_showing_key_points_brings_the_question_back(three_points):
    three_points.drawer, three_points.source_view = "answer", {"kind": "page", "card": 1}
    three_points.cases.show_key_points(True)
    assert three_points.drawer == "case" and three_points.source_view is None
    three_points.drawer = "answer"
    three_points.cases.show_key_points(False)
    assert three_points.drawer == "answer"


def test_next_question_starts_without_key_points(three_points):
    d = three_points.cases
    d.show_key_points(True)
    d.end()
    d.ask()
    assert three_points.snapshot("display")["case"]["points"] == []
    d.end()
    assert json.loads(records(three_points)[-1].read_text(encoding="utf-8"))["key_points"] == []


def test_lookup_is_recorded(talking):
    from xiaoshen.answering import Answer

    refs = {1: {"index": 1, "title": "Hypokalemia in infants", "doi": "10.1/x", "abstract": "LONG"}}
    d = talking.cases
    d.note_lookup(Answer("1", "嬰兒低血鉀", "openevidence", "answered", references=refs))
    d.note_lookup(Answer("2", "低血鉀治療", "pubmed", "answered"))
    d.note_lookup(Answer("3", "簡報問題", "deck", "answered"))
    d.note_lookup(Answer("4", "查不到", "pubmed", "not_found"))
    d.end()
    saved = json.loads(records(talking)[0].read_text(encoding="utf-8"))
    assert saved["lookups"] == [
        {"question": "嬰兒低血鉀", "citations": [{"title": "Hypokalemia in infants", "doi": "10.1/x"}]},
        {"question": "低血鉀治療", "citations": []}]
    d.note_lookup(Answer("5", "結束後才查", "openevidence", "answered"))
    assert len(d.session.lookups) == 2
