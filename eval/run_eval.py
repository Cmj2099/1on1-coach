"""판정 AI 정확도 측정: 정답 등급을 붙인 리더 발언으로 일치율을 잰다.

실행: python3 eval/run_eval.py            (사례당 1번)
      python3 eval/run_eval.py --repeat 2 (같은 발언을 2번 판정해 일관성도 잰다)
결과는 화면과 eval/last_result.md에 남는다. 정답 등급은 eval/judge_cases.json에서 고친다.
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import app  # noqa: E402

app.load_keys()
REPEAT = int(sys.argv[sys.argv.index("--repeat") + 1]) if "--repeat" in sys.argv else 1
ORDER = app.GRADE_ORDER


def judge_case(c):
    sc = app.SCENARIOS[c["scenario"]]
    hist = [{"role": "member", "text": c["member_said"]}, {"role": "leader", "text": c["leader"]}]
    return [app.judge(sc, app.clean_history(hist), []) for _ in range(REPEAT)]


cases = json.loads((HERE / "judge_cases.json").read_text(encoding="utf-8"))
with cf.ThreadPoolExecutor(8) as ex:
    results = list(ex.map(judge_case, cases))

exact = near = same = 0
rows, confusion = [], {}
for c, runs in zip(cases, results):
    got = runs[0]["grade"]
    exact += got == c["expected"]
    near += abs(ORDER.index(got) - ORDER.index(c["expected"])) <= 1
    same += len({r["grade"] for r in runs}) == 1
    confusion[(c["expected"], got)] = confusion.get((c["expected"], got), 0) + 1
    if got != c["expected"]:
        rows.append(f"| {c['id']} | {c['leader']} | {c['expected']} | {got} | {runs[0]['evidence']} |")

n = len(cases)
lines = [
    f"# 판정 AI 정확도 ({dt.date.today()}, 모델 {os.environ.get('OPENAI_MODEL') or 'gpt-4.1-mini'})",
    "",
    f"- 사례 {n}개 (정답 등급은 eval/judge_cases.json)",
    f"- 정확 일치: {exact}/{n} = {exact / n:.0%}",
    f"- 한 단계 이내 일치: {near}/{n} = {near / n:.0%}  (등급 순서: {' < '.join(ORDER)})",
]
if REPEAT > 1:
    lines.append(f"- 일관성: 같은 발언을 {REPEAT}번 판정해 모두 같았던 비율 {same}/{n} = {same / n:.0%}")
lines += ["", "## 정답과 판정 (행: 정답, 열: AI 판정)", "", "| 정답 \\ 판정 | " + " | ".join(ORDER) + " |",
          "|" + "---|" * (len(ORDER) + 1)]
for e in ORDER:
    lines.append(f"| {e} | " + " | ".join(str(confusion.get((e, g), "")) for g in ORDER) + " |")
if rows:
    lines += ["", "## 어긋난 사례", "", "| id | 리더 발언 | 정답 | AI 판정 | AI 판정 근거 |", "|---|---|---|---|---|", *rows]

report = "\n".join(lines)
(HERE / "last_result.md").write_text(report + "\n", encoding="utf-8")
print(report)
