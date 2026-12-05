"""코치 AI 채점 일관성 측정: 같은 대화를 여러 번 채점해 축별 점수가 얼마나 흔들리는지 본다.

설계 문서의 채점 검증 관문 3번(같은 대화를 반복 채점해 편차가 5점 만점에 0.5점 이내인지)을 따른다.
실행: python3 eval/run_coach_consistency.py            (대화마다 3번)
      python3 eval/run_coach_consistency.py --repeat 5
결과는 화면과 eval/coach_consistency.md에 남는다. 표본 대화는 eval/sample_conversations.json.
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import pathlib
import statistics as st
import sys

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import app  # noqa: E402

app.load_keys()
REPEAT = int(sys.argv[sys.argv.index("--repeat") + 1]) if "--repeat" in sys.argv else 3
samples = json.loads((HERE / "sample_conversations.json").read_text(encoding="utf-8"))
jobs = [(s, i) for s in samples for i in range(REPEAT)]
with cf.ThreadPoolExecutor(6) as ex:
    runs = list(ex.map(lambda j: app.coach({"scenario": j[0]["scenario"], "history": j[0]["history"], "met": j[0]["met"]}), jobs))

lines = [f"# 코치 채점 일관성 ({dt.date.today()}, 모델 {os.environ.get('OPENAI_MODEL') or 'gpt-4.1-mini'}, 대화마다 {REPEAT}번)", "",
         "편차 = 반복 채점의 평균에서 가장 멀리 떨어진 점수까지의 거리. 기준: 5점 만점에 0.5점 이내.", ""]
worst = 0
for s in samples:
    rs = [r for (smp, _), r in zip(jobs, runs) if smp is s]
    totals = [r["total"] for r in rs]
    lines += [f"## {s['id']}", "", f"- 총점(100점): {totals} → 범위 {max(totals) - min(totals)}점", "",
              "| 축 | 점수들 | 평균 | 최대 편차 |", "|---|---|---|---|"]
    for k, a in app.AXES.items():
        scores = [x["score"] for r in rs for x in r["axes"] if x["key"] == k and not x["na"]]
        if not scores:
            lines.append(f"| {a['name']} | 해당 없음 | - | - |")
            continue
        mean = st.mean(scores)
        dev = max(abs(x - mean) for x in scores)
        worst = max(worst, dev)
        lines.append(f"| {a['name']} | {scores} | {mean:.1f} | {dev:.2f}{' ⚠' if dev > 0.5 else ''} |")
    lines.append("")
lines.append(f"**전체 최대 편차 {worst:.2f}점 → {'기준(0.5점) 통과' if worst <= 0.5 else '기준(0.5점) 미달: 루브릭 기준 문구를 더 구체화해야 함'}**")

report = "\n".join(lines)
(HERE / "coach_consistency.md").write_text(report + "\n", encoding="utf-8")
print(report)
