"""실행: python3 test_app.py — AI 호출 없이 서버 쪽 규칙만 확인한다."""
import app

SC = app.SCENARIOS["perf-drop"]  # 조건: fact_based, workload, wellbeing


def fake(judge_out, reply_out=None):
    """temperature 0 호출은 판정 AI, 나머지는 팀원 AI로 보고 정해진 답을 돌려준다."""
    app.chat = lambda messages, temperature: judge_out if temperature == 0 else (reply_out or {"reply": "네", "reason": "-"})


def run_turn(openness=30, met=None):
    return app.turn({"scenario": "perf-drop", "openness": openness, "met": met or [],
                     "history": [{"role": "member", "text": "죄송합니다"}, {"role": "leader", "text": "괜찮아요"}]})


# 1) 판정 delta는 등급 범위로 고정된다: '압박'인데 +5를 주면 -6.
fake({"grade": "압박", "delta": 5, "behaviors": ["directive", "없는태그"]})
r = run_turn(30)
assert r["delta"] == -6 and r["behaviors"] == ["directive"], r

# 1-1) 부정 태그가 있으면 판정 AI가 쓴 등급과 상관없이 서버가 부정 등급을 정한다.
fake({"grade": "부정", "delta": -12, "behaviors": ["open_question", "comparison"]})
assert run_turn(30)["grade"] == "상처"
fake({"grade": "좋음", "delta": 5, "behaviors": ["open_question", "but_empathy"]})
assert run_turn(30)["grade"] == "어긋남"

# 2) 오르는 폭은 마음이 열릴수록 줄어든다: 30에서 +10 → round(10 × 0.85) = 8.
fake({"grade": "핵심", "delta": 40})
r = run_turn(30)
assert r["delta"] == 8 and r["openness"] == 38, r

# 3) 조건을 하나도 못 풀면 49에서 멈춘다.
fake({"grade": "좋음", "delta": 7})
r = run_turn(45)
assert r["openness"] == app.CAP_NONE and r["delta"] == 4 and r["capped"] == app.CAP_NONE, r

# 4) 조건을 일부만 풀면 69에서 멈추고, 판정 AI가 새로 푼 조건이 met에 더해진다.
fake({"grade": "핵심", "delta": 10, "conditions_met": ["workload", "없는조건"]})
r = run_turn(66, met=["fact_based"])
assert r["met"] == ["fact_based", "workload"] and r["openness"] == app.CAP_SOME, r

# 5) 조건을 모두 풀면 70을 넘을 수 있다.
fake({"grade": "핵심", "delta": 10, "conditions_met": ["wellbeing"]})
r = run_turn(66, met=["fact_based", "workload"])
assert r["openness"] > app.REVEAL_AT and len(r["met"]) == 3, r

# 6) 부정 발언에 섞인 좋은 말로는 조건이 풀리지 않는다.
fake({"grade": "어긋남", "delta": -2, "conditions_met": ["workload"]})
r = run_turn(40)
assert r["met"] == [] and r["delta"] == -2, r

# 7) 하락은 0 아래로 내려가지 않고, 판정 등급이 엉뚱하면 오류로 알린다.
fake({"grade": "상처", "delta": -50})
assert run_turn(5)["openness"] == 0
fake({"grade": "최고"})
try:
    run_turn()
    raise AssertionError("RuntimeError가 나야 함")
except RuntimeError:
    pass

# 8) 팀원 AI가 빈 대사를 주면 자리표시 문구로 채운다.
fake({"grade": "무난", "delta": 2}, {"reply": "", "reason": ""})
assert run_turn()["reply"] == "(잠시 말이 없다)"

# 9) 잘못된 요청은 거절한다: 리더 발언이 마지막이 아님 / 코칭은 2턴부터 / 없는 상황.
for bad in (lambda: app.turn({"scenario": "perf-drop", "history": [{"role": "member", "text": "a"}]}),
            lambda: app.coach({"scenario": "perf-drop", "history": [{"role": "leader", "text": "a"}]}),
            lambda: app.turn({"scenario": "없음", "history": [{"role": "leader", "text": "a"}]})):
    try:
        bad()
        raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass

# 10) 코칭용 기록에는 판정과 반응 변화가 붙고, 습관 집계는 판정 태그를 그대로 센다.
h = app.clean_history([
    {"role": "member", "text": "오프닝", "openness": 35},
    {"role": "leader", "text": "요즘 어때요?"},
    {"role": "member", "text": "그냥요", "openness": 40, "delta": 5, "reason": "조금 편함", "grade": "좋음", "behaviors": ["open_question"]},
    {"role": "leader", "text": "힘내요"},
    {"role": "member", "text": "네", "openness": 38, "delta": -2, "grade": "어긋남", "behaviors": ["empty_praise"]}])
t = app.transcript(h)
assert "판정 좋음(열린 질문)" in t and "35→40, +5" in t and "오프닝  (" not in t, t
assert app.habit_counts(h) == {"good": [["열린 질문", 1]], "bad": [["빈 칭찬·격려", 1]]}, app.habit_counts(h)

# 11) 닫힌 질문은 중립이라 등급을 부정으로 만들지 않는다.
fake({"grade": "없음", "delta": 0, "behaviors": ["closed_question"]})
assert run_turn(30)["grade"] == "없음"

# 12) 조언·설교가 연달아 나오면 '어긋남'이 '압박'으로 무거워진다.
fake({"grade": "어긋남", "delta": -3, "behaviors": ["righting_reflex"]})
r = app.turn({"scenario": "perf-drop", "openness": 40, "history": [
    {"role": "member", "text": "죄송합니다"}, {"role": "leader", "text": "우선순위 표를 만들면 되겠네요"},
    {"role": "member", "text": "네...", "behaviors": ["righting_reflex"]}, {"role": "leader", "text": "그리고 아침에 일찍 오면 돼요"}]})
assert r["grade"] == "압박" and r["delta"] <= -6, r

# 13) 코칭: 총점은 서버가 가중치로 계산하고, 해당 없는 축은 빼고 환산한다. 비하·비밀 약속은 자동으로 필수 통과 항목에 오른다.
five = {k: {"score": 5, "quote": "q", "comment": "c", "alternative": "a"} for k in app.AXES}
assert app.rubric_total(five, []) == 100
assert app.rubric_total({**five, "listening": {"score": 0}}, []) == 75          # 경청(25점)을 통째로 잃음
assert app.rubric_total({**five, "feedback": {"score": 0}}, ["feedback"]) == 100  # 제외한 축은 영향 없음
hist = [{"role": "member", "text": "오프닝", "openness": 30},
        {"role": "leader", "text": "절대 아무한테도 말 안 할게요"},
        {"role": "member", "text": "네", "openness": 28, "delta": -2, "grade": "어긋남", "behaviors": ["unkeepable_promise"]},
        {"role": "leader", "text": "요즘 어때요?"},
        {"role": "member", "text": "그냥요", "openness": 33, "delta": 5, "grade": "좋음", "behaviors": ["open_question", "complex_reflection"]}]
fake({"summary": "s", "axes": five, "red_flags": ["위기 신호 무시"]})
c = app.coach({"scenario": "crisis-signal", "history": hist, "met": ["notice"]})
assert c["total"] == 100 and [a["key"] for a in c["axes"] if a["na"]] == ["feedback"], c["axes"]
assert c["red_flags"] == ["지킬 수 없는 비밀 약속", "위기 신호 무시"], c["red_flags"]
m = {x["label"]: x["value"] for x in c["metrics"]}
assert m["반영 : 질문"] == "1 : 1" and m["열린 질문 비율"] == "100%" and m["감정·의미 반영 비율"] == "100%", m
assert c["skill_feedback"] is None  # 스킬을 고르지 않으면 스킬 평가가 없다.
fake({"summary": "s", "axes": five, "skill_feedback": {"summary": "좋음", "best_quote": "요즘 어때요?", "missed": "", "try_next": "t", "x": 1}})
c2 = app.coach({"scenario": "crisis-signal", "history": hist, "met": [], "skill": "oars"})
assert c2["skill_feedback"] == {"summary": "좋음", "best_quote": "요즘 어때요?", "missed": "", "try_next": "t"}, c2["skill_feedback"]
c3 = app.coach({"scenario": "crisis-signal", "history": hist, "met": [], "skill": "없는스킬"})
assert c3["skill_feedback"] is None
assert c["reflection"]["trust"] == "그대로" and (c["reflection"]["start"], c["reflection"]["end"]) == (30, 33), c["reflection"]

# 14) 맞춤 캐릭터: 화면에서 온 시나리오는 길이를 자르고, 필수 정보가 없으면 거절한다.
custom = {"name": "민준 대리", "situation": "s", "persona": "p", "hidden": "h", "scarf": "x", "opening": "o",
          "conditions": {"C 1!": "a", "c2": "b"}, "start": 99, "persona_extra": "무시됨", "exclude_axes": ["feedback", "없음"]}
sc = app.get_scenario({"scenario": custom})
assert list(sc["conditions"]) == ["c1", "c2"] and sc["start"] == 45 and sc["exclude_axes"] == ["feedback"] and sc["level"] == "맞춤", sc
for bad in ({**custom, "hidden": ""}, {**custom, "conditions": {}}, "없는상황"):
    try:
        app.get_scenario({"scenario": bad})
        raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass
fake({"grade": "좋음", "delta": 5, "behaviors": ["open_question"]})
r = app.turn({"scenario": custom, "openness": 30, "history": [{"role": "member", "text": "o"}, {"role": "leader", "text": "요즘 어때요?"}]})
assert r["grade"] == "좋음"

# 15) 음성: (행동 묘사)는 빼고 읽고, 모르는 목소리는 기본값으로 바꾼다.
sent = {}
app.openai_post = lambda path, body: sent.update(body) or b"ID3"
audio, ctype = app.tts({"text": "(한숨을 쉬며) 네... 알겠습니다.", "voice": "없는목소리"})
assert ctype == "audio/mpeg" and sent["input"] == "네... 알겠습니다." and sent["voice"] == "alloy", sent

# 16) 메일: 설정이 없으면 Unavailable(화면이 메일 앱으로 대신), 허용 목록 밖 주소는 거절.
import os
for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_ALLOWED_TO"):
    os.environ.pop(k, None)
try:
    app.email({"to": "a@b.com"})
    raise AssertionError("Unavailable이 나야 함")
except app.Unavailable:
    pass
os.environ.update(SMTP_HOST="smtp.example.com", SMTP_USER="me@example.com", SMTP_PASSWORD="x", MAIL_ALLOWED_TO="@company.com")
for to in ("남@other.com", "주소아님"):
    try:
        app.email({"to": to})
        raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass

# 17) 챗봇: 마지막 메시지가 질문이어야 하고, 맞춤 캐릭터 생성은 별칭과 주제가 있어야 한다.
app.chat = lambda messages, temperature, json_mode=True: "답변"
assert app.assistant({"messages": [{"role": "user", "content": "GROW가 뭐예요?"}]}) == {"reply": "답변"}
for bad in (lambda: app.assistant({"messages": []}), lambda: app.generate({"profile": {"alias": "민준"}, "topic": "없는주제"})):
    try:
        bad()
        raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass

# 19) 면담 준비·회고: 형식을 다듬고, 모르는 스킬 id는 기본값으로, 필수 입력이 없으면 거절한다.
app.chat = lambda messages, temperature, json_mode=True: {
    "skill": "없는스킬", "goal": "g", "opening": "o", "flow": [{"step": "G", "line": "l", "x": 1}, "잘못된 값"],
    "questions": ["q1", "", "q2"], "avoid": [{"say": "s", "why": "w", "instead": "i"}], "checklist": ["c"]}
pl = app.plan({"topic": "위임", "situation": "리드를 맡기고 싶음", "skill": "oskar"})
assert pl["skill"] == "oskar" and pl["flow"] == [{"step": "G", "line": "l"}] and pl["questions"] == ["q1", "q2"], pl
app.chat = lambda messages, temperature, json_mode=True: {"insight": "i", "next_skill": "clear", "improve": ["a"]}
rt = app.retro({"plan": {"goal": "g"}, "actual": {"hard": "반박함", "reaction": 9}})
assert rt["next_skill"] == "clear" and rt["improve"] == ["a"], rt
for bad in (lambda: app.plan({"topic": "위임"}), lambda: app.retro({"actual": {}})):
    try:
        bad()
        raise AssertionError("ValueError가 나야 함")
    except ValueError:
        pass

# 18) 말 습관 분석: 군말·얼버무림·지시형·질문형·말 속도를 규칙으로 센다.
hs = app.speech_habits(app.clean_history([
    {"role": "member", "text": "o"},
    {"role": "leader", "text": "음 그냥 좀 늦지 마세요. 어떻게 생각하세요?", "secs": 6},
    {"role": "member", "text": "네"},
    {"role": "leader", "text": "다음 주까지 해야 해요."}]))
v = {m["label"]: m["value"] for m in hs}
assert v["군말"] == "음 1회" and v["얼버무림"] == "좀 1회, 그냥 1회", v
assert v["질문으로 끝난 문장"] == "1/3" and v["지시·당위형 문장"] == "2개", v
assert v["말 속도"].startswith("분당 "), v   # 말로 한 발언만으로 계산

print("ok")
