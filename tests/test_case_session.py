"""病例討論的一次提問：各畫面看得到什麼、紀錄存什麼。學員口頭回答，程式不收回覆。病例都是虛構的。"""
import json

import pytest
from fakes import case_point

from xiaoshen.case_points import KeyPoint
from xiaoshen.case_session import CaseSession


@pytest.fixture
def session():
    return CaseSession(case_point(key_points=[KeyPoint("尿氯低", 3, "urine chloride 8"), KeyPoint("血壓正常")]), "D", 1, 2)


def test_view_fields_are_fixed(session):
    d, h = session.view_for_display(), session.view_for_host()
    assert d == {"id": session.id, "status": "open", "number": 1, "total": 2, "stage_label": "鑑別診斷",
                 "question": "請寫下前 3 個鑑別診斷", "followups": [], "points": []}
    assert set(h) == set(d) | {"page", "stage", "key_points", "points_shown", "preset"}
    assert h["points_shown"] is False and h["preset"] == ["哪一項檢驗最能區分？"]


def test_display_hides_teacher_material(session):
    text = json.dumps(session.view_for_display(), ensure_ascii=False)
    for secret in ("尿氯低", "血壓正常", "哪一項檢驗最能區分", "Gitelman"):
        assert secret not in text, secret


def test_all_key_points_show_together(session):
    session.points_shown = True
    assert session.view_for_display()["points"] == ["尿氯低", "血壓正常"]  # 照簡報整理的順序，不含簡報原文
    assert session.view_for_host()["points_shown"] is True


def test_record_fields(session):
    session.end()
    rec = session.record()
    assert set(rec) == {"deck", "page", "stage", "question", "asked_at", "ended_at", "followups", "key_points", "lookups"}
    assert (rec["deck"], rec["page"], rec["stage"], rec["question"]) == ("D", 2, "鑑別診斷", "請寫下前 3 個鑑別診斷")
    assert rec["asked_at"] <= rec["ended_at"] and session.status == "ended"
    assert rec["followups"] == [] and rec["lookups"] == [] and rec["key_points"] == []


def test_record_drops_text_that_looks_like_phi(session):
    session.projected = ["病歷號 1234567 的病人？", "還缺什麼？"]
    session.points_projected = True
    session.point.key_points[1].text = "病歷號 1234567 血壓正常"
    session.end()
    rec = session.record()
    assert rec["followups"] == ["已略過：疑似識別資訊", "還缺什麼？"]
    assert rec["key_points"] == ["尿氯低", "已略過：疑似識別資訊"]
