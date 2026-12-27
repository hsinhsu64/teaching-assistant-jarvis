"""測試共用的假文字模型。"""


class FakeLLM:
    def __init__(self, *responses, exc=None):
        self.responses = list(responses)
        self.exc = exc
        self.calls = []

    def generate_json(self, model, system, prompt, schema, timeout=90, thinking=""):
        self.calls.append({"model": model, "system": system, "prompt": prompt, "schema": schema, "thinking": thinking})
        if self.exc:
            raise self.exc
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


def case_point(page=2, **kw):
    """病例討論的一個提問（虛構病例）。"""
    from xiaoshen.case_points import CasePoint, KeyPoint

    base = dict(id="p1", page=page, stage="differential", question="請寫下前 3 個鑑別診斷",
                key_points=[KeyPoint("尿氯低", 3, "urine chloride 8")], followups=["哪一項檢驗最能區分？"],
                answer_terms=["Gitelman", "巴特氏症候群"])
    return CasePoint(**{**base, **kw})


def ask_case(state, page=1, **kw):
    """打開病例討論、核准這一頁的提問並發出；回傳 CaseSession。簡報要正在播放。"""
    state.cases.set_enabled(True)
    state.cases.put_drafts([case_point(**{"page": page, "answer_terms": [], **kw})], [])
    assert state.cases.approve() == []
    state.goto(page - 1)
    return state.cases.ask()
