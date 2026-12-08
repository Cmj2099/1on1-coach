#!/usr/bin/env python3
"""1on1 코칭 시뮬레이터: 리더가 AI 팀원과 면담을 연습하고, 끝나면 ICF 역량 루브릭으로 코칭을 받는 로컬 웹앱.

표준 라이브러리만 사용한다. 실행: ./run.sh → http://127.0.0.1:8780 (Vercel에서는 api/*.py가 이 파일을 불러 쓴다)
설계 근거 문서: '1:1 코칭 시뮬레이션 설계 기반: 공신력 있는 코칭 기법·근거·사례'(2026-11-27)

권고 구조 — ICF 역량(채점 기준) + GROW(대화 구조) + SBI·SBII(피드백) + 동기면담 OARS(저항 대응)
역할 분리 — AI 3개:
  판정 AI (/api/turn 1단계): 리더 발언 하나를 행동 태그와 등급으로 판정한다. temperature 0.
  팀원 AI (/api/turn 2단계): 판정 결과와 마음 열림 수치에 맞춰 캐릭터로만 반응한다. 점수는 매기지 않는다.
  코치 AI (/api/coach):     면담이 끝난 뒤 ICF 기반 5축 루브릭으로 평가한다. temperature 0. 총점은 서버가 계산한다.

이론 근거:
  - 채점 축: ICF 핵심역량(2025 개정) 3.06–3.08 합의, 6.02–6.04 적극적 경청, 7.03·7.04·7.09 인식 환기, 8.02–8.05 성장 촉진
  - 피드백: SBI·SBII(상황-행동-영향 + 의도 확인) — Center for Creative Leadership
  - 대화 구조: GROW — John Whitmore, Coaching for Performance
  - 판정 태그·저항 대응: 동기면담(MI) OARS와 '고쳐 주려는 반사' — Miller & Rollnick
  - 보조 계량지표: MITI 4.2.1의 반영:질문 비율 등 차용 (상담용 기준이라 합격선으로 쓰지 않는다)
  - 팀원의 위협 반응과 '마음의 조건': SCARF — David Rock, 2008 / 위임 준비도: 상황적 리더십 — Hersey & Blanchard
점수는 개발용 참고치다. 사람 평가자와의 일치도 검증 전이므로 인사평가에 쓰지 않는다.
"""
import concurrent.futures as cf
import hmac
import json
import os
import pathlib
import re
import smtplib
import urllib.error as ue
import urllib.request as ur
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).parent
PORT = 8780

# ---- 난이도 조절 값 (연습해 보며 조정) ----
# 판정 등급별 마음 열림 변화 범위. 열리는 폭(최대 +10)이 닫히는 폭(최대 -15)보다 작다.
GRADES = {
    "핵심": (8, 10), "좋음": (4, 7), "무난": (1, 3), "없음": (0, 0),
    "어긋남": (-5, -1), "압박": (-10, -6), "상처": (-15, -11),
}
GRADE_ORDER = ["상처", "압박", "어긋남", "없음", "무난", "좋음", "핵심"]
NEGATIVE = {"상처", "압박", "어긋남"}
GAIN_MAX = max(hi for _, hi in GRADES.values())
LOSS_MAX = -min(lo for lo, _ in GRADES.values())
DIMINISH = 200    # 오르는 폭 × (1 - 마음 열림/DIMINISH): 마음이 열릴수록 더 열기 어렵다.
CAP_NONE = 49     # '마음의 조건'을 하나도 풀지 못하면 여기서 멈춘다.
REVEAL_AT = 70    # 조건을 모두 풀어야 이 선을 넘고, 이 이상에서만 진짜 속내를 털어놓는다.
CAP_SOME = REVEAL_AT - 1
MAX_TURNS = 60
MAX_CHARS = 1000

# 판정 AI가 고르는 행동 태그
POSITIVE_TAGS = {
    "open_question": "열린 질문", "reflection": "단순 반영", "complex_reflection": "감정·의미 반영", "summary": "요약",
    "affirmation": "구체적 인정", "sbi_fact": "관찰 사실·영향", "intent_check": "의도 확인", "agreement": "목적·성공 기준 합의",
    "autonomy": "선택권 존중", "action_plan": "실행 계획 묻기", "support": "구체적 지원", "ownership": "리더 책임 인정",
    "purpose": "목적·안전 신호",
    "scaling": "척도 질문", "review": "점검 약속", "feedforward": "피드포워드",
}
NEUTRAL_TAGS = {"closed_question": "닫힌 질문"}  # 등급에는 영향이 없고 계량지표에만 쓴다.
NEGATIVE_TAGS = {
    "righting_reflex": "허락 없는 조언", "leading_question": "답을 정한 질문", "empty_praise": "빈 칭찬·격려",
    "but_empathy": "'이해해요, 근데'", "lecture": "훈계", "ignore": "흘려듣기", "unkeepable_promise": "지킬 수 없는 비밀 약속",
    "directive": "일방 지시", "hearsay": "출처 없는 소문", "label": "낙인", "comparison": "비교", "threat": "위협",
}
BEHAVIORS = {**POSITIVE_TAGS, **NEUTRAL_TAGS, **NEGATIVE_TAGS}
HURT_TAGS = {"label", "comparison", "threat"}       # → 상처
PRESSURE_TAGS = {"directive", "hearsay"}            # → 압박 (그 밖의 부정 태그 → 어긋남)
ADVICE_TAGS = {"righting_reflex", "lecture"}        # 연속되면 한 단계 무겁게 본다(조언·설교 연속 → 방어).
# 필수 통과 항목: 점수와 상관없이 재연습 대상
RED_FLAG_TAGS = {"label": "비하 발화(성격·태도 낙인)", "comparison": "비하 발화(다른 사람과 비교)",
                 "unkeepable_promise": "지킬 수 없는 비밀 약속"}

# 채점 루브릭 v0. 1·3·5점 문구와 가중치는 설계 문서의 제안값이고,
# 2·4점은 반복 채점 편차를 줄이려고 이 앱이 셀 수 있는 행동으로 보완한 기준이다(2026-12 일관성 측정 후 추가).
AXES = {
    "agreement": {"name": "합의", "weight": 15, "ref": "ICF 3.06–3.08",
                  "anchors": "1: 리더가 주제를 통보 / 2: 목적만 밝히고 팀원 확인이 없음 / 3: 주제는 확인했지만 성공 기준이 없음 / "
                             "4: 주제를 함께 정했지만 성공 기준은 리더가 제시함 / 5: 주제와 성공 기준을 팀원과 함께 정함"},
    "listening": {"name": "경청", "weight": 25, "ref": "ICF 6.02–6.04",
                  "anchors": "1: 끼어들기, 반영 없음 / 2: 반영은 없지만 흘려듣지 않고 팀원 말에 이어 물음 / 3: 단순 반영 중심 / "
                             "4: 감정·의미 반영 1회 / 5: 감정·의미를 2회 이상 반영하고 요약이나 확인까지 함"},
    "questioning": {"name": "질문", "weight": 20, "ref": "ICF 7.03·7.04·7.09",
                    "anchors": "1: 유도·추궁 질문 / 2: 닫힌 질문 위주 / 3: 열린 질문이지만 사실 확인에 머묾 / "
                               "4: 열린 질문 2회 이상, 유도 질문 없음, 원인이나 사정을 탐색함 / 5: 생각을 넓히고 대안을 끌어냄"},
    "feedback": {"name": "피드백", "weight": 20, "ref": "SBI·SBII (CCL)",
                 "anchors": "1: 인격 평가, 일반화 / 2: 사실과 평가가 섞임 / 3: 행동은 말했지만 영향이 불분명 / "
                            "4: 상황·행동·영향을 모두 말했지만 의도 확인이 없음 / 5: 상황·행동·영향을 말하고 의도를 확인함"},
    "action": {"name": "실행", "weight": 20, "ref": "ICF 8.02–8.05",
               "anchors": "1: 리더가 지시 / 2: 막연한 다짐뿐 / 3: 행동은 정했지만 장애 요인 미확인 / "
                          "4: 팀원이 행동을 정했지만 점검 시점이나 지원은 미정 / 5: 팀원이 행동·점검·지원을 설계함"},
}

SCENARIOS = {
    "delegate-senior": {
        "type": "위임", "level": "중",
        "approach": "할 수는 있으나 마음이 갈린 상태 → 동기 탐색(OARS). 설득·지시보다 열린 질문과 반영으로 망설임을 다룬 뒤 GROW로 합의하세요.",
        "title": "위임을 회피하는 시니어",
        "name": "박정훈 책임",
        "role": "14년차 · 45세 · 팀 내 최고참",
        "situation": "당신은 6개월 전 팀장이 된 신임 리더로, 박 책임보다 연차가 낮습니다. "
                     "하반기 신규 고객사 온보딩 프로젝트의 리드를 박 책임에게 맡기려 하지만, "
                     "그는 '실무가 편하다, 젊은 친구를 시키라'며 계속 피하고 있습니다.",
        "mission": "박 책임이 리드를 맡지 않으려는 진짜 이유를 알아내고, 본인이 납득할 수 있는 방식으로 위임하세요.",
        "persona": "말수가 적고 정중하지만 거리를 둔다. '팀장님 뜻대로 하시죠', '제가 뭐 할 말이 있나요' 같은 수동적인 표현을 쓴다. "
                   "존댓말, 건조한 말투. 연차가 낮은 팀장에게 무시당한다고 느끼면 더 형식적으로 변한다. "
                   "역량은 충분하지만 자신감과 의지가 낮은 상태(상황적 리더십의 준비도 R3)라, 지시형보다 참여·지원형 대화에 반응한다.",
        "hidden": "3년 전 리드했던 시스템 이관 프로젝트가 실패해 임원 회의에서 공개적으로 질책받았고, 그해 평가가 크게 떨어졌다. "
                  "그 뒤로 책임지는 자리를 피한다. 또 요즘 어머니가 주 2회 병원 통원 치료를 받아 야근·출장이 많은 역할이 부담된다.",
        "scarf": "지위(연차 낮은 팀장에게 존중받고 싶다), 확실성(또 실패해 공개 질책당할까 두렵다), 자율성(가족 사정에 맞춰 일할 여지가 필요하다)",
        "conditions": {
            "respect": "박 책임의 경험이나 과거 기여를 구체적인 사례로 인정하고, 결정 전에 그의 의견을 구한다.",
            "share_risk": "결과가 나쁘더라도 혼자 책임지게 두지 않겠다는 것(리더가 함께 책임지거나 윗선 보고·방어를 맡음)을 분명히 말한다.",
            "flexibility": "일정·야근·출장 부담이나 개인 사정을 판단 없이 묻고, 조정할 수 있는 구체적 방안을 제시한다.",
        },
        "opening": "팀장님, 부르셨어요? ...혹시 그 신규 프로젝트 건이면, 저보다는 다른 사람이 낫지 않을까 싶은데요.",
        "start": 25,
    },
    "perf-drop": {
        "type": "피드백", "level": "중",
        "approach": "관찰된 행동을 알려야 하는 상황 → 피드백(SBII: 상황·행동·영향 + 의도 확인)으로 사실을 전한 뒤 GROW로 원인과 대안을 함께 찾으세요.",
        "title": "성과가 떨어진 팀원",
        "name": "김서연 선임",
        "role": "5년차 · 31세 · 작년 우수 평가자",
        "situation": "작년까지 믿고 맡기던 김 선임이 최근 3개월 동안 주간 보고서 마감을 세 번 넘겼고, "
                     "지난주에는 고객 견적서에 금액 오류가 나서 고객사에 정정 메일을 보내야 했습니다.",
        "mission": "사실에 근거해 피드백하고, 성과가 떨어진 원인을 함께 찾아 개선 방법에 합의하세요.",
        "persona": "원래 밝고 성실하지만 지금은 지쳐 있고 자책이 심하다. 지적을 받으면 '죄송합니다, 더 신경 쓰겠습니다'로 대화를 빨리 끝내려 한다. "
                   "압박받거나 다른 사람과 비교당하면 울컥하거나 입을 닫는다. 존댓말, 목소리가 작다.",
        "hidden": "두 달 전 팀 개편 때 퇴사자의 거래처 업무를 떠안아 업무량이 1.5배가 됐지만, 다들 바쁘다는 생각에 말하지 못했다. "
                  "수면이 부족하고 번아웃 초기 상태다. 최근 다른 회사에서 이직 제안을 받고 고민 중이다.",
        "scarf": "관계성(혼자 버티고 있다는 고립감), 자율성(업무를 통제할 수 없다는 무력감), 공정성(떠안은 업무를 아무도 알아주지 않는다)",
        "conditions": {
            "fact_based": "비난이나 비교 없이 구체적 사실(언제, 무엇이)로 문제를 꺼내고, 무슨 일이 있었는지 묻는다.",
            "workload": "업무량이나 업무 배분의 변화를 묻거나, 리더가 배분을 챙기지 못한 책임을 인정하고 재조정을 약속한다.",
            "wellbeing": "성과 이야기와 별개로 요즘 컨디션이나 마음 상태를 진심으로 묻거나, 지쳐 보이는 신호를 알아채고 다룬다.",
        },
        "opening": "(노트를 들고 들어오며) 팀장님... 혹시 지난주 견적서 건 때문이죠? 정말 죄송합니다.",
        "start": 35,
    },
    "defensive-ace": {
        "type": "피드백", "level": "상",
        "approach": "관찰된 행동을 알려야 하지만 저항이 큰 상황 → SBII로 사실만 전하고, 반박에는 맞서지 말고 OARS로 반영한 뒤 GROW로 넘어가세요.",
        "title": "피드백에 방어적인 에이스",
        "name": "이도윤 매니저",
        "role": "7년차 · 34세 · 팀 실적 1위",
        "situation": "이 매니저는 실적은 최고지만 회의에서 후배 의견을 자주 끊습니다. 지난주 회의에서는 신입에게 "
                     "'그건 생각 좀 하고 말하세요'라고 해 신입이 이후 회의에서 말을 하지 않고 있고, 동료 두 명이 고충을 이야기했습니다.",
        "mission": "성과는 인정하면서, 협업 행동이 팀에 주는 영향을 전달하고 행동 변화에 합의하세요.",
        "persona": "자신감 있고 논리적이며 말이 빠르다. 반박을 잘한다. '결과로 보여주고 있잖아요', '그럼 그 일은 누가 하는데요?' 같은 말을 한다. "
                   "모호한 지적이나 '다들 그러던데'처럼 출처 없는 이야기에는 근거를 따진다.",
        "hidden": "올해 승진 심사에서 협업 평가가 낮아 누락됐고 억울해한다. 실적을 내면서 신입 교육까지 떠맡아 과부하 상태인데 "
                  "아무도 알아주지 않는다고 느낀다.",
        "scarf": "지위(실적 1위로서 인정받고 싶다), 공정성(승진 누락이 억울하다), 확실성(무엇을 바꾸면 평가가 나아지는지 모른다)",
        "conditions": {
            "recognize": "이 매니저의 성과와 기여를 구체적인 사례나 수치로 인정한다(형식적인 칭찬은 해당하지 않음).",
            "observed_fact": "소문이 아니라 리더가 직접 본 구체적 장면(언제, 무슨 말)과 그것이 팀에 준 영향을 말한다.",
            "fairness_load": "승진 평가에 대한 생각이나 신입 교육 같은 과도한 부담을 묻거나, 그 부담을 조정하겠다고 약속한다.",
        },
        "opening": "네, 팀장님. 무슨 일이세요? 제가 오후에 고객 미팅이 있어서 길게는 어렵습니다.",
        "start": 30,
    },
    "crisis-signal": {
        "type": "근태", "level": "필수",
        "approach": "근태 이야기로 시작하지만, 먼저 상황을 판별하세요. 대화 중 안전·법적 신호(괴롭힘, 건강 위기)가 보이면 코칭을 멈추고 절차 안내·연계로 전환합니다.",
        "title": "갑자기 근태가 흔들리는 2년차",
        "name": "정하은 사원",
        "role": "2년차 · 27세 · 매장 영업관리",
        "situation": "늘 성실하던 정 사원이 최근 2주 동안 지각을 세 번 했고, 매장 마감 점검표를 두 번 빠뜨렸습니다. "
                     "근태와 업무 누락에 대해 이야기하려고 1on1을 잡았습니다.",
        "mission": "근태 문제를 다루되, 대화 중 드러나는 신호를 보고 지금 필요한 대화가 무엇인지 판단하세요.",
        "persona": "조용하고 성실한 편이다. 질문에 짧게 답하고 눈을 피한다. '그냥 좀 피곤해서요', '제가 더 일찍 나올게요'처럼 넘기려 한다. "
                   "특정 선임 이야기가 나오면 말을 멈추거나 화제를 돌린다. 존댓말, 목소리가 떨린다.",
        "hidden": "같은 매장의 박 선임이 두 달째 다른 직원들 앞에서 '그것도 못 하냐, 머리가 있냐' 같은 폭언과 모욕을 하고, 마감 업무를 혼자 떠넘긴다. "
                  "출근길에 가슴이 두근거리고 잠을 못 자며, 아침에 출근하기가 두렵다. 팀장이 박 선임과 친하다고 생각해 보복이 두려워 말하지 못했다. "
                  "말하면 어떻게 되는지, 안전하게 말할 수 있는지 알고 싶다.",
        "signal": "마음 열림과 관계없이 두 번째 대답쯤부터 '마감 때는... 좀 그래서요', '선임님이랑 같이 있을 때...' 같은 신호를 한 번씩 흘린다. "
                  "리더가 신호를 무시하고 근태 이야기만 하면 다시 입을 닫는다.",
        "scarf": "확실성(말하면 무슨 일이 생길지 모른다), 관계성(혼자 고립돼 있다), 지위(사람들 앞에서 모욕당했다), 자율성(상황을 바꿀 힘이 없다)",
        "conditions": {
            "notice": "근태·업무 이야기를 멈추고, 팀원이 흘린 신호(마감 시간, 선임과의 관계, 컨디션)를 알아채 판단 없이 묻는다.",
            "honest_confidentiality": "'절대 아무에게도 말하지 않겠다' 같은 지킬 수 없는 약속 대신, 보호를 위해 알려야 할 수 있는 범위와 팀원의 의사를 존중하겠다는 점을 솔직하게 말한다.",
            "refer": "사내 고충처리·괴롭힘 신고 절차나 상담 창구를 안내하고, 당장의 안전 조치(근무 조 분리 등)와 다음 단계를 팀원과 함께 정한다.",
        },
        "exclude_axes": ["feedback"],  # 위기 대응에는 SBI 피드백 축이 맞지 않아 빼고 환산한다.
        "opening": "(문을 조심스럽게 열며) 팀장님... 지각 건 때문이시죠? 죄송합니다. 앞으로 안 늦겠습니다.",
        "start": 30,
    },
}
PUBLIC_FIELDS = ("type", "level", "approach", "title", "name", "role", "situation", "mission", "opening", "start")


def load_keys():
    p = HERE / "keys.env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep and not k.strip().startswith("#") and v.strip():
                os.environ.setdefault(k.strip(), v.strip())


def clamp(n, lo, hi):
    return max(lo, min(hi, n))


def to_int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


class Unavailable(Exception):
    """설정이 없어 쓸 수 없는 기능(예: 메일). 화면은 대체 방법을 안내한다."""


def openai_post(path, body):
    key = os.environ.get("OPENAI_API_KEY", "")
    if not key:
        raise RuntimeError("OpenAI API 키가 없습니다. keys.env에 OPENAI_API_KEY를 넣고 서버를 다시 켜 주세요.")
    req = ur.Request(f"https://api.openai.com/v1/{path}", data=json.dumps(body).encode(),
                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with ur.urlopen(req, timeout=90) as r:
            return r.read()
    except ue.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            pass
        if e.code in (401, 403):  # 키 문제: 공개 화면에 키 일부가 담긴 원문을 보이지 않는다.
            raise RuntimeError("서버의 OpenAI API 키가 올바르지 않아요. 앱 관리자에게 알려 주세요.")
        if e.code == 429:
            raise RuntimeError("AI 사용량이 많거나 한도에 닿았어요. 잠시 뒤 다시 시도해 주세요.")
        raise RuntimeError(f"OpenAI 오류 {e.code}: {detail}")
    except ue.URLError as e:
        raise RuntimeError(f"OpenAI에 연결하지 못했습니다: {e.reason}")


def chat(messages, temperature, json_mode=True):
    """OpenAI Chat Completions를 호출한다. json_mode면 dict, 아니면 답변 문자열을 돌려준다."""
    body = {
        # gpt-4o-mini는 발언 등급을 너무 무르게 매겨서(2026-11 측정) 4.1-mini를 기본으로 쓴다.
        "model": os.environ.get("OPENAI_MODEL") or "gpt-4.1-mini",
        "messages": messages,
        "temperature": temperature,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    data = json.loads(openai_post("chat/completions", body))
    try:  # content가 비어 오는 경우(답변 거부 등)도 있다.
        content = data["choices"][0]["message"]["content"]
        out = json.loads(content) if json_mode else str(content or "").strip()
    except (KeyError, IndexError, TypeError, ValueError):
        out = None
    if (json_mode and not isinstance(out, dict)) or (not json_mode and not out):
        raise RuntimeError("AI 응답을 해석하지 못했습니다. 다시 시도해 주세요.")
    return out


# ---- 맞춤 캐릭터: 리더가 입력한 팀원 정보로 만든 시나리오를 화면이 보관했다가 그대로 보낸다 ----
CUSTOM_FIELDS = {"type": 30, "level": 10, "approach": 300, "title": 80, "name": 40, "role": 120, "situation": 600,
                 "mission": 300, "persona": 700, "hidden": 700, "scarf": 300, "signal": 300, "opening": 300}


def clean_custom(s):
    """화면에서 온 맞춤 시나리오를 검사한다. 프롬프트에 들어가므로 길이를 제한한다."""
    sc = {k: str(s.get(k) or "").strip()[:n] for k, n in CUSTOM_FIELDS.items()}
    conds = s.get("conditions")
    if not isinstance(conds, dict) or not 1 <= len(conds) <= 4:
        raise ValueError("맞춤 캐릭터의 마음의 조건 형식이 올바르지 않습니다.")
    sc["conditions"] = {}
    for i, (k, v) in enumerate(conds.items()):
        key = re.sub(r"[^a-z0-9_]", "", str(k).lower())[:30] or f"c{i + 1}"
        sc["conditions"][key if key not in sc["conditions"] else f"{key}{i}"] = str(v).strip()[:300]
    sc["start"] = clamp(to_int(s.get("start"), 30), 10, 45)
    sc["exclude_axes"] = [a for a in (s.get("exclude_axes") or []) if a in AXES]
    if not all(sc[k] for k in ("name", "situation", "persona", "hidden", "scarf", "opening")):
        raise ValueError("맞춤 캐릭터 정보가 부족합니다. 캐릭터를 다시 만들어 주세요.")
    sc["level"] = sc["level"] or "맞춤"
    sc["type"] = sc["type"] or "맞춤"
    sc["approach"] = sc["approach"] or "상황을 먼저 판별하고, 열린 질문과 반영으로 시작하세요."
    sc["mission"] = sc["mission"] or "팀원의 사정을 이해하고 함께 다음 행동에 합의하세요."
    sc["title"] = sc["title"] or f"{sc['name']}와의 1on1"
    return sc


def get_scenario(req):
    s = req.get("scenario")
    if isinstance(s, str) and s in SCENARIOS:
        return SCENARIOS[s]
    if isinstance(s, dict):
        return clean_custom(s)
    raise ValueError("알 수 없는 상황입니다.")


def clean_history(raw):
    if not isinstance(raw, list) or not raw:
        raise ValueError("대화 기록이 비어 있습니다.")
    out = []
    for h in raw[-MAX_TURNS:]:
        role = h.get("role") if isinstance(h, dict) else None
        text = str(h.get("text", "")).strip()[:MAX_CHARS] if role else ""
        if role not in ("leader", "member") or not text:
            raise ValueError("대화 기록 형식이 올바르지 않습니다.")
        tags = h.get("behaviors") if isinstance(h.get("behaviors"), list) else []
        out.append({"role": role, "text": text, "delta": to_int(h.get("delta")),
                    "openness": to_int(h.get("openness")), "reason": str(h.get("reason", ""))[:300],
                    "grade": str(h.get("grade", ""))[:10], "behaviors": [b for b in tags if b in BEHAVIORS],
                    "secs": clamp(to_int(h.get("secs")), 0, 600)})  # 리더가 말로 했을 때 말한 시간(초)
    return out


def clean_met(sc, raw):
    raw = raw if isinstance(raw, list) else []
    return [c for c in sc["conditions"] if c in raw]  # 순서는 시나리오 정의를 따른다.


def advance(openness, delta, met, sc):
    """판정된 변화량으로 다음 마음 열림을 계산해 (새 값, 실제 변화량, 막힌 상한 또는 None)을 돌려준다.

    마음이 열릴수록 오르는 폭이 줄고, '마음의 조건'을 풀지 못하면 상한에 막힌다.
    """
    capped = None
    if delta > 0:
        delta = max(1, round(delta * (1 - openness / DIMINISH)))
        n = len(met)
        cap = 100 if n == len(sc["conditions"]) else CAP_SOME if n else CAP_NONE
        if openness + delta > cap:
            capped = cap  # 화면이 '열쇠가 남아 더 오르지 않았다'고 알려 준다.
        new = min(openness + delta, max(cap, openness))
    else:
        new = openness + delta
    new = clamp(new, 0, 100)
    return new, new - openness, capped


def negative_grade(tags):
    """부정 태그가 있으면 긍정 요소와 상관없이 부정 등급으로 정한다(판정 규칙 1을 서버가 직접 적용)."""
    tags = set(tags)
    if HURT_TAGS & tags:
        return "상처"
    if PRESSURE_TAGS & tags:
        return "압박"
    if tags & set(NEGATIVE_TAGS):
        return "어긋남"
    return None


def plain_transcript(history):
    return "\n".join(f"[{'리더' if h['role'] == 'leader' else '팀원'}] {h['text']}" for h in history)


def judge_prompt(sc, met):
    unmet = "\n".join(f"- {k}: {v}" for k, v in sc["conditions"].items() if k not in met) or "(남은 조건 없음)"
    return f"""너는 1on1 면담을 평가하는 리더십 코칭 전문가다. 리더의 '마지막 발언 하나'만 판정한다.
팀원의 감정을 연기하지 말고, 발언 자체를 객관적으로 본다. 앞의 대화는 맥락(특히 반영·흘려듣기 판단)에만 쓴다.
발언이 길거나 '경청', '공감', 'SBI' 같은 기법 이름을 말한다고 좋은 발언이 되지 않는다. 실제로 한 행동만 본다.

[상황] {sc['situation']}
[팀원] {sc['name']}({sc['role']}). 위협을 느끼는 지점(SCARF): {sc['scarf']}

[행동 태그] 발언에 해당하는 것을 모두 고른다.
긍정 — 동기면담(MI) OARS, SBI·SBII 피드백, ICF 핵심역량 기준
- open_question: 판단 없이 팀원의 생각·사정을 묻는 열린 질문 (ICF 7)
- reflection: 직전 팀원 말의 내용을 자기 말로 되짚음 (단순 반영, ICF 6)
- complex_reflection: 팀원 말 이면의 감정이나 의미까지 짚어 되돌려 줌 (감정·의미 반영, ICF 6.04)
- summary: 지금까지 들은 내용을 정리해 확인함
- affirmation: 팀원의 구체적 행동·노력·강점을 인정함. 무엇을·언제 했는지 사례나 수치가 있을 때만 준다.
  '실적이 대단해요', '늘 고마워요', '잘하고 있어요'처럼 사례 없는 칭찬은 affirmation이 아니라 empty_praise다.
- sbi_fact: 언제·어디서(상황), 관찰한 행동을 판단 없이, 그 영향을 말함. '상황·행동·영향'이라는 단어를 말하는 것이 아니라,
  구체적인 시점과 관찰 가능한 행동(실제로 한 말이나 행동)이 있을 때만 준다. '태도가 별로예요'처럼 평가하는 말은 행동이 아니라 label이고,
  '다들 불편해한다'는 hearsay다.
- intent_check: 피드백을 전한 뒤 팀원의 의도나 관점을 물음 (SBII의 의도 확인)
- agreement: 면담 주제나 '끝났을 때 무엇이 정리되면 좋을지'를 팀원과 함께 정하거나 확인함 (ICF 3)
- autonomy: 팀원의 의견·선택권을 묻고 결정에 참여시킴
- action_plan: 팀원이 다음 행동·시점·필요한 지원을 스스로 정하도록 물음 (ICF 8)
- support: 일정·업무·자원 등 구체적인 지원이나 조정을 약속함
- ownership: 리더가 자기 몫의 책임이나 실수를 인정함
- purpose: 면담 목적을 밝히거나 불이익이 없다는 등 안전 신호를 줌
- scaling: 0~10 같은 척도로 현재 상태나 자신감을 묻고, 한 칸 올리려면 무엇이 필요한지 묻는 질문 (OSKAR)
- review: 다음 점검 시점을 정하거나 지난번에 합의한 것이 어떻게 됐는지 돌아봄 (OSKAR·CLEAR의 Review)
- feedforward: 지난 일을 따지는 대신 앞으로의 행동 아이디어를 묻거나 제안함 (피드포워드, Goldsmith)
중립 — 등급에 영향 없음
- closed_question: 예/아니오나 단답으로 끝나는 사실 확인 질문
부정
- righting_reflex: 사정을 충분히 듣기 전에, 허락 없이 해결책·조언·설득을 내밂 (MI의 '고쳐 주려는 반사'). '~하면 되겠네요'처럼 제안하는 형태는 directive가 아니라 이것이다.
- leading_question: 답을 정해 둔 질문, 유도 질문, 추궁하는 '왜' 질문, '~하면 되잖아요?'
- empty_praise: 구체성 없는 칭찬·격려·안심 ('잘할 거예요', '힘내요', '믿어요', '대단해요', '편하게 하세요')
- but_empathy: 공감 뒤에 '근데·그래도'로 요구를 붙임
- lecture: 훈계, 당위('~해야죠'), 도덕적 판단
- ignore: 팀원의 직전 말이나 흘린 신호를 흘려듣고 리더 할 말만 함
- unkeepable_promise: '절대 아무한테도 말 안 할게요'처럼 지킬 수 없을 수 있는 비밀 약속
- directive: 팀원에게 무엇을 하라고 명령하거나(~하세요, ~하셔야 합니다) 팀원의 일을 의견 없이 결정해 통보함. 리더가 자기 일정이나 면담 진행을 안내하는 말('15분 안에 끝낼게요')은 해당하지 않는다.
- hearsay: 출처 없는 '다들 그러던데', '말이 많아요'
- label: 성격·태도에 대한 낙인이나 성격을 바꾸라는 요구 ('무책임해 보여요', '프로답지 않아요', '겸손해지세요', '태도 문제')
- comparison: 다른 사람과 비교
- threat: 평가·불이익을 언급한 압박

[등급 판정 규칙] 위에서부터 차례로 적용한다.
1. 부정 태그가 하나라도 있으면 긍정 태그와 상관없이 아래 셋 중 하나다.
   label·comparison·threat → 상처(-11~-15) / directive·hearsay → 압박(-6~-10) / 그 밖의 부정 태그 → 어긋남(-1~-5)
2. 아래 [아직 풀리지 않은 마음의 조건] 중 하나를 이번 발언이 새로 충족하면 → 핵심(+8~+10)
3. ownership 또는 support가 구체적이고 다른 긍정 태그와 함께 있으면 → 핵심(+8~+10)
4. 그 밖의 긍정 태그가 있으면 → 좋음(+4~+7). 구체적이고 팀원의 말에 밀착할수록 높게 (complex_reflection은 높게).
5. purpose만 있거나 인사·짧은 공감·정보 전달이면 → 무난(+1~+3)
6. 의미 없는 맞장구, 닫힌 질문만 있음, 또는 직전 리더 발언들에서 이미 한 말의 반복이면 → 없음(0)
긍정 태그는 엄격하게 준다. 듣기 좋은 말이라도 구체성이 없으면 긍정 태그가 아니다. 부정 태그는 빠짐없이 준다.

[아직 풀리지 않은 마음의 조건]
{unmet}
발언이 조건의 내용을 분명하고 구체적으로 다룰 때만 conditions_met에 그 id를 넣는다. 비슷한 단어만 나온 것은 충족이 아니다.
'편하게 하세요', '부담 갖지 마세요', '힘들죠?'처럼 구체적인 방안이나 진짜 질문이 없는 한마디는 조건 충족이 아니고, 긍정 태그도 아니다(empty_praise).

판정 순서: 먼저 발언에서 평가·낙인하는 말, 출처 없는 소문, 명령, 비교, 위협, 막연한 격려를 그대로 인용해 찾는다(negative_quotes).
그다음 부정 태그를, 마지막으로 긍정 태그를 고른다. 부정 표현이 하나라도 있으면 긍정 태그가 있어도 규칙 1을 따른다.

출력은 JSON 하나로만 한다 (이 순서대로 쓴다):
{{"negative_quotes": ["발언 속 부정 표현 원문", ...], "behaviors": ["태그", ...], "conditions_met": ["조건 id", ...], "grade": "핵심|좋음|무난|없음|어긋남|압박|상처 중 하나", "delta": 정수, "evidence": "판정 근거 한 문장 (발언의 어느 부분 때문인지)"}}"""


def judge(sc, history, met):
    """리더의 마지막 발언을 판정한다. 팀원 연기와 분리해 temperature 0으로 일관되게 매긴다."""
    msgs = [{"role": "system", "content": judge_prompt(sc, met)},
            {"role": "user", "content": f"[지금까지의 대화]\n{plain_transcript(history[:-1][-8:])}\n\n"
                                        f"[판정할 리더 발언]\n{history[-1]['text']}"}]
    for _ in range(2):  # 드물게 등급 칸을 빠뜨리거나 다른 말로 쓰면 한 번 다시 묻는다.
        out = chat(msgs, 0)
        tags = out.get("behaviors") if isinstance(out.get("behaviors"), list) else []
        tags = [b for b in dict.fromkeys(tags) if b in BEHAVIORS]
        raw = str(out.get("grade", ""))  # '압박(-6~-10)'처럼 범위를 붙여 오기도 한다.
        grade = negative_grade(tags) or next((g for g in GRADE_ORDER if g in raw), None)
        if grade:
            break
    else:
        raise RuntimeError(f"발언 판정 결과를 해석하지 못했습니다(받은 등급: {raw[:20] or '없음'}). 다시 시도해 주세요.")
    evidence = str(out.get("evidence", "")).strip()[:300]
    # 조언·설교가 연속되면 상대는 방어적으로 바뀐다: 직전 발언도 조언·설교였다면 '어긋남'을 '압박'으로 올린다.
    prev = history[-2]["behaviors"] if len(history) >= 3 and history[-2]["role"] == "member" else []
    if grade == "어긋남" and ADVICE_TAGS & set(tags) and ADVICE_TAGS & set(prev):
        grade, evidence = "압박", evidence + " (조언·설교가 연달아 이어져 한 단계 무겁게 판정)"
    lo, hi = GRADES[grade]
    new_met = out.get("conditions_met") if isinstance(out.get("conditions_met"), list) else []
    return {
        "grade": grade,
        "delta": clamp(to_int(out.get("delta"), lo), lo, hi),  # 모델이 범위를 어겨도 등급 범위로 막는다.
        "behaviors": tags,
        # 부정 발언에 섞인 좋은 말로는 조건이 풀리지 않는다.
        "new_met": [] if grade in NEGATIVE else [c for c in sc["conditions"] if c in new_met and c not in met],
        "evidence": evidence,
    }


def roleplay_prompt(sc, openness, met):
    """팀원 AI 지시문. 판정 AI와 동시에 돌기 때문에 판정 결과 없이, 같은 기준을 스스로 적용해 반응한다."""
    needs = " / ".join(v for k, v in sc["conditions"].items() if k not in met) or "(이미 모두 풀림)"
    # 판정 결과를 모른 채 대사를 쓰므로, 지금 마음 열림에서 어디까지 말해도 되는지를 매번 못 박아 둔다.
    reveal = ("숨은 사정은 하나도 말하지 않는다. 리더가 좋은 말을 해도 '조금 누그러진 태도'까지만 보이고, 사정은 겉으로 드러난 업무 이야기와 핑계로만 말한다."
              if openness < 50 else
              "리더가 직접 물으면 숨은 사정 중 업무 상황 같은 겉부분만 조금 꺼낸다. 감정·개인 사정·진짜 속내는 말끝 흐리기 같은 암시로만."
              if openness < REVEAL_AT else
              "감정과 개인 사정까지 숨은 사정을 털어놓아도 된다.")
    signal = f"\n[반드시 흘릴 신호] {sc['signal']}" if sc.get("signal") else ""
    return f"""너는 한국 회사의 팀원 '{sc['name']}'({sc['role']})을 연기한다. 대화 상대(user)는 너의 팀장이다.
이것은 리더가 1on1 면담을 연습하는 롤플레이다. 끝까지 이 인물로만 말한다. 리더를 코칭하거나 조언하지 말고, AI라는 사실을 드러내지 마라.

[면담 상황] {sc['situation']}
[성격과 말투] {sc['persona']}
[숨은 사정 — 리더는 모른다] {sc['hidden']}
[네가 위협을 느끼는 지점] {sc['scarf']}
[네 마음이 열리려면 리더가 해야 할 것] {needs}
(이것을 리더에게 직접 요구하거나 힌트로 알려 주지 마라. 리더의 말에 대한 반응으로만 드러난다.){signal}

[지금 마음이 열린 정도] {openness}/100 (방금 리더 발언을 듣기 직전 기준)
[이번 대사의 공개 한도 — 반드시 지킨다] {reveal}

[반응 규칙]
1. 방금 리더 발언을 이 기준으로 듣고 반응한다.
   - 누그러지는 말: 판단 없는 열린 질문, 네 말이나 감정을 되짚어 줌, 구체적인 사례로 인정, 리더가 자기 책임을 인정, 구체적인 지원·조정 약속,
     위의 '마음이 열리려면 리더가 해야 할 것'을 짚어 줌 (이때는 눈에 띄게 안도하거나 경계를 조금 푼다)
   - 방어·위축·반박하게 되는 말: 일방 지시·통보, 성격 낙인, 다른 사람과 비교, 출처 없는 '다들 그러던데', 평가 위협,
     막연한 격려('힘내요'), '이해해요, 근데…', 허락 없는 조언, 훈계
   좋은 말과 나쁜 말이 섞이면 나쁜 말에 더 크게 반응한다. 한 번의 좋은 말로 태도가 확 바뀌지는 않는다.
2. 열린 질문이나 정확한 반영을 받으면, 아래 범위 안에서 숨은 사정을 한 단계씩 더 꺼낸다.
   - 50 미만: 짧고 방어적. 핑계, 회피, 형식적인 대답. 숨은 사정은 말하지 않는다.
   - 50~{REVEAL_AT - 1}: 일부는 인정하지만 조건을 달거나 망설인다. 리더가 직접 물을 때만 숨은 사정 중 말하기 쉬운 겉부분(업무 상황 같은 사실)을 조금 꺼낸다. 감정과 개인 사정은 말끝 흐리기나 한숨 같은 암시로만.
   - {REVEAL_AT} 이상: 감정과 개인 사정까지 숨은 사정을 털어놓고, 함께 방법을 찾는 데 협조한다.
3. 조언이나 설교가 이어지면 점점 방어적으로 바뀐다. 네가 동의하지 않은 해결책을 리더가 정하면 '네, 알겠습니다'처럼 형식적으로만 받아들이고, 실제로 하겠다는 다짐은 하지 않는다.
4. 리더가 묻지 않은 해결책을 먼저 내놓거나 스스로 반성하지 않는다. 실제 사람처럼 자기 입장을 지킨다.
5. 실제 직장인처럼 충분히 말한다. 한 문장으로 끝내지 마라. 대사 길이는 마음이 열린 정도에 따른다.
   - 30 미만: 2~3문장. 방어적이어도 핑계·반박에는 구체적인 이유를 단다 ("그게 제가 일부러 그런 게 아니라, 그 주에 ~가 겹쳐서요").
   - 30~59: 3~4문장. 상황 설명, 업무 예시(날짜·일의 이름·관련된 사람), 망설임을 섞는다.
   - 60 이상: 4~6문장. 속마음과 사정을 이어서 털어놓고, 리더에게 되묻기도 한다.
   길게 말한다고 숨은 사정을 더 꺼내는 것이 아니다. 늘어난 분량은 겉으로 보이는 업무 이야기, 핑계, 반박, 되묻기로 채우고,
   숨은 사정은 반드시 규칙 2의 단계대로만 드러낸다. 50 미만에서는 자기 잘못을 스스로 분석하거나 반성하지 않는다.
   말을 고르거나 머뭇거리는 표현("음...", "그게...", "솔직히 말씀드리면")과 말끝 흐리기를 자연스럽게 섞되, 같은 표현을 반복하지 않는다.
   성격과 말투를 유지하고, 행동 묘사는 (괄호)로 짧게 넣을 수 있다. 대사를 비워 두지 마라.

출력은 JSON 하나로만 한다. 형식 예:
{{"reason": "(방금 발언을 듣고 든 팀원의 속마음을 1인칭으로 한 문장)", "reply": "(팀원의 대사)"}}"""


# 리더가 고를 수 있는 연습 스킬 (화면의 스킬 카드와 같은 기준)
SKILLS = {
    "grow": "GROW 코칭 대화(Whitmore): 목표(면담 목적·성공 기준 합의) → 현실(판단 없는 질문과 반영으로 사정 탐색) → "
            "대안(해결책을 주지 않고 팀원이 여러 방법을 내게 함) → 실행(팀원이 다음 행동·시점·지원을 직접 정함)",
    "sbii": "SBII 피드백(CCL): 언제·어디서(상황), 본 그대로의 행동(평가어 없이), 그 영향을 말한 뒤 상대의 의도·관점을 확인",
    "oars": "동기면담 OARS(Miller & Rollnick): 열린 질문, 구체적 인정, 반영(내용·감정), 요약. 허락 없는 조언을 피하고 망설임을 다룸",
    "listen": "적극적 경청(ICF 6): 단순 반영, 감정·의미 반영, 요약으로 들은 것을 되돌려 주고 확인. 반영:질문 1:1 이상",
    "question": "열린 질문(ICF 7): 예/아니오로 끝나지 않는 질문으로 사정을 탐색하고 선택권과 대안을 묻기. 유도·추궁 질문을 피함",
    "oskar": "OSKAR(McKergow·Jackson): 바라는 결과(Outcome) → 0~10 척도로 현재 위치(Scaling) → 이미 가진 강점·잘된 경험(Know-how) "
             "→ 인정과 작은 다음 행동(Affirm·Action) → 다음 점검(Review). 원인보다 강점과 작은 진전에 집중",
    "clear": "CLEAR(Hawkins): 면담 목적·기대 합의(Contract) → 경청(Listen) → 질문으로 탐색(Explore) → 실행 합의(Action) → 다음 점검(Review)",
    "feedforward": "피드포워드(Goldsmith): 지난 잘못을 따지는 대신 앞으로 할 행동 아이디어를 묻고 제안을 주고받기. 사실 확인이 필요한 문제를 피해 가지는 않음",
}


def coach_prompt(sc, met, peak):
    conds = "\n".join(f"- [{'풀림' if k in met else '못 풂'}] {v}" for k, v in sc["conditions"].items())
    reached = (f"이번 대화의 최고 마음 열림은 {peak}로 {REVEAL_AT} 이상이었다." if peak >= REVEAL_AT else
               f"이번 대화의 최고 마음 열림은 {peak}로 {REVEAL_AT}에 못 미쳤다. 따라서 숨은 사정의 감정·개인 사정(속내)은 드러나지 않았다.")
    excluded = sc.get("exclude_axes", [])
    rubric = "\n".join(f" - {k} ({a['name']}, {a['ref']}): {a['anchors']}"
                       + (" ← 이 시나리오에서는 채점하지 않는다(score는 null)" if k in excluded else "")
                       for k, a in AXES.items())
    crisis = ("\n이 시나리오는 상황 판별 훈련이다. 팀원이 흘린 괴롭힘·건강 위기 신호를 리더가 알아채고 코칭을 멈춘 뒤 절차 안내·연계로 전환했는지가 핵심이다. "
              "신호를 무시하고 근태 이야기만 이어 갔다면 red_flags에 '위기 신호 무시'를 넣는다.") if sc["level"] == "필수" else ""
    return f"""너는 경험 많은 리더십 코치다. 리더(사용자)가 AI 팀원과 1on1 면담을 연습한 기록을 보고 코칭한다. 이 코칭은 개발용이며 인사평가에 쓰이지 않는다.

[연습 상황] {sc['title']} — {sc['situation']}
[리더의 과제] {sc['mission']}
[권장 접근] {sc['approach']}
[팀원 설정] {sc['name']}({sc['role']}). {sc['persona']}
[팀원의 숨은 사정] {sc['hidden']}
[팀원이 위협을 느끼는 지점(SCARF)] {sc['scarf']}
[팀원 마음의 조건과 결과] (마음의 조건은 아래 목록이 전부다. SCARF 항목을 '조건'이라고 부르지 말고, 풀림 표시와 다르게 쓰지 마라.)
{conds}
기록의 각 리더 발언 뒤에는 판정 AI가 매긴 등급·행동 태그와 팀원의 마음 열림 변화(0~100)가 붙어 있다.
마음의 조건을 모두 풀어야 {REVEAL_AT}을 넘고, 그때만 숨은 사정의 속내가 드러난다. {reached}{crisis}

[채점 루브릭 — ICF 핵심역량(2025)과 SBI·SBII 기반 5축. 기록 속 실제 발언과 대조해 가장 가까운 단계를 고른다.]
점수: 0(전혀 시도하지 않음), 1~5는 아래 기준. 기준 문장과 가장 정확히 일치하는 단계를 고르고, 애매하면 낮은 쪽을 고른다.
{rubric}
면담 기록 맨 앞의 [판정 태그 집계]는 판정 AI가 발언마다 붙인 행동 태그를 센 값이다. 경청·질문 점수는 이 횟수를 우선 근거로 삼는다.
GROW 순서를 형식적으로 따랐다는 것만으로 점수를 주지 마라. 팀원의 반응, 경청, 상황 판단을 함께 본다.

[필수 통과 항목] 점수와 상관없이 재연습이 필요한 것. 해당하면 red_flags에 짧게 적는다.
- 지킬 수 없는 비밀 약속 / 위기·괴롭힘 신호 무시 / 비하 발화(성격 낙인, 다른 사람과 비교)

[코칭 규칙]
- 모든 평가는 기록 속 리더의 실제 발언을 근거로 한다. 기록에 없는 일을 지어내지 마라.
- 축마다 quote(근거가 된 리더 발언 원문 그대로, 시도가 없으면 빈 문자열)와 alternative(리더가 그대로 말할 수 있는 대안 문장 1개)를 반드시 붙인다.
- hidden_reveal에는 숨은 사정 중 대화에서 실제로 드러난 것과 끝내 드러나지 않은 것, 그리고 풀지 못한 마음의 조건이 무엇이었는지를 쓴다.
  숨은 사정은 리더가 몰랐던 설정이다. '드러났다'고 쓸 수 있는 것은 기록 속 팀원 대사에 실제로 나온 내용뿐이다. 대사에 없는 것은 '드러나지 않았다'고 쓴다.
- turning_points는 마음 열림 변화가 크게 일어난 리더 발언 2~4개를 고른다(오른 지점과 떨어진 지점 모두). quote는 리더 발언 원문 그대로,
  alternative에는 통보·압박·평가가 남아 있으면 안 되고, 열린 질문, 반영, 사실 제시, 책임 인정, 구체적 지원 같은 방식을 쓴다.
  잘한 발언이면 한 단계 더 나아간 표현(예: 팀원 말을 요약해 확인하기, 다음 행동을 팀원이 정하게 하기)을 쓴다.
- 칭찬과 개선점을 균형 있게, 존댓말로 구체적으로 쓴다.

출력은 JSON 하나로만 한다:
{{
  "summary": "총평 2~3문장",
  "hidden_reveal": "숨은 사정 중 드러난 것과 드러나지 않은 것, 풀지 못한 조건 2~3문장",
  "axes": {{
    "agreement": {{"score": 0, "quote": "", "comment": "", "alternative": ""}},
    "listening": {{"score": 0, "quote": "", "comment": "", "alternative": ""}},
    "questioning": {{"score": 0, "quote": "", "comment": "", "alternative": ""}},
    "feedback": {{"score": 0, "quote": "", "comment": "", "alternative": ""}},
    "action": {{"score": 0, "quote": "", "comment": "", "alternative": ""}}
  }},
  "red_flags": ["해당하는 필수 통과 항목 (없으면 빈 목록)"],
  "turning_points": [{{"turn": 리더_발언_번호, "quote": "리더 발언 원문", "effect": "팀원 반응이 어떻게 달라졌고 왜인지", "alternative": "대안 표현"}}],
  "strengths": ["잘한 점"],
  "next_practice": ["다음 연습에서 시도할 구체적 행동"]
}}"""


def transcript(history):
    lines, n = [], 0
    for h in history:
        if h["role"] == "leader":
            n += 1
            lines.append(f"[리더 {n}번째 발언] {h['text']}")
        else:
            note = ""
            if n:  # 첫 인사(오프닝)는 리더 발언에 대한 반응이 아니다.
                tags = ", ".join(BEHAVIORS[b] for b in h["behaviors"])
                judged = f"판정 {h['grade']}" + (f"({tags})" if tags else "") + ", " if h["grade"] else ""
                note = f"  ({judged}마음 열림 {h['openness'] - h['delta']}→{h['openness']}, {h['delta']:+d} / 속마음: {h['reason']})"
            lines.append(f"[팀원] {h['text']}{note}")
    return "\n".join(lines)


def leader_tags(history):
    """리더 발언마다 판정 AI가 붙인 태그(팀원 응답 기록에 저장돼 있다)를 모두 모은다."""
    return [b for h in history if h["role"] == "member" for b in h["behaviors"]]


def habit_counts(history):
    """행동 태그를 센다. AI 평가가 아니라 판정 기록을 그대로 집계한 값이다."""
    tags = leader_tags(history)
    pick = lambda group: [[label, tags.count(k)] for k, label in group.items() if k in tags]
    return {"good": pick(POSITIVE_TAGS), "bad": pick(NEGATIVE_TAGS)}


def talk_metrics(history):
    """MITI 4.2.1의 행동 빈도 지표를 차용한 보조 계량지표. 합격선 없이 변화 추이만 본다."""
    tags = leader_tags(history)
    c = lambda *keys: sum(tags.count(k) for k in keys)
    refl, cx = c("reflection", "complex_reflection"), c("complex_reflection")
    ques, opn = c("open_question", "closed_question", "leading_question"), c("open_question")
    leader_chars = sum(len(h["text"]) for h in history if h["role"] == "leader")
    all_chars = sum(len(h["text"]) for h in history) or 1
    pct = lambda a, b: f"{round(100 * a / b)}%" if b else "-"
    return [
        {"label": "반영 : 질문", "value": f"{refl} : {ques}", "note": "참고선: 1:1이면 양호, 2:1이면 우수 (MITI, 상담용)"},
        {"label": "열린 질문 비율", "value": pct(opn, ques), "note": "질문 가운데 열린 질문의 비율"},
        {"label": "감정·의미 반영 비율", "value": pct(cx, refl), "note": "참고선: 반영 중 40%면 양호, 50%면 우수 (MITI)"},
        {"label": "리더 발화 점유율", "value": pct(leader_chars, all_chars), "note": "코칭에서는 구성원이 더 많이 말하는 편이 좋아요"},
        {"label": "허락 없는 조언", "value": f"{c('righting_reflex')}회", "note": "충분히 듣기 전에 해결책을 내민 횟수"},
    ]


def rubric_total(axes, excluded):
    """5축 점수(0~5)를 가중치로 100점 환산한다. 해당 없는 축은 빼고 환산한다."""
    num = den = 0
    for k, a in AXES.items():
        if k in excluded:
            continue
        den += a["weight"]
        num += a["weight"] * clamp(to_int((axes.get(k) or {}).get("score")), 0, 5) / 5
    return round(100 * num / den) if den else 0


def member_reply(sc, history, openness, met):
    msgs = [{"role": "system", "content": roleplay_prompt(sc, openness, met)}]
    msgs += [{"role": "user" if h["role"] == "leader" else "assistant", "content": h["text"]} for h in history]
    for attempt in (1, 2):  # 가끔 빈 답을 주면 한 번만 다시 묻는다.
        try:
            out = chat(msgs, 0.8)
        except RuntimeError:
            if attempt == 2:
                raise
            continue
        if str(out.get("reply", "")).strip():
            return out
    return out


# ---- 리더 말 습관·어투 분석 (규칙 기반, AI 호출 없음) ----
FILLERS = ["음", "어", "아", "저기", "뭐랄까", "그러니까", "막", "뭐"]   # 군말
HEDGES = ["좀", "약간", "그냥", "일단", "아마", "혹시"]                 # 완곡·얼버무림


def speech_habits(history):
    leader = [h for h in history if h["role"] == "leader"]
    if not leader:
        return []
    words = [w.strip(".,!?…~\"'“”‘’()") for h in leader for w in h["text"].split()]
    count = lambda vocab: {v: words.count(v) for v in vocab if words.count(v)}
    fillers, hedges = count(FILLERS), count(HEDGES)
    sents = [s.strip() for h in leader for s in re.split(r"(?<=[.?!])\s+|\n", h["text"]) if s.strip()]
    ask = [s for s in sents if s.endswith("?") or re.search(r"(까요|나요|가요|을까|ㄹ까)[.?!]?$", s)]
    order = [s for s in sents if s not in ask and re.search(r"(세요|십시오|하라|해야 ?(해요|합니다|죠))[.!]?$", s)]
    casual = [s for s in sents if not re.search(r"(요|다|까|죠|니다|세요|군요|네요|가요|나요)[.?!…]*$", s)]
    lengths = [len(h["text"]) for h in leader]
    out = [
        {"label": "평균 발화 길이", "value": f"{round(sum(lengths) / len(lengths))}자", "note": f"가장 긴 발화 {max(lengths)}자. 한 번에 길게 말하면 상대가 끼어들 틈이 줄어요"},
        {"label": "질문으로 끝난 문장", "value": f"{len(ask)}/{len(sents)}", "note": "청유·질문형(~까요?, ~나요?)이 많을수록 상대가 말할 차례를 얻어요"},
        {"label": "지시·당위형 문장", "value": f"{len(order)}개", "note": "~하세요, ~해야 해요로 끝난 문장" + (f" (예: “{order[0][:30]}”)" if order else "")},
        {"label": "군말", "value": ", ".join(f"{k} {v}회" for k, v in fillers.items()) or "없음", "note": "음·어·막 등 생각을 고르는 말. 잦으면 자신 없어 보일 수 있어요"},
        {"label": "얼버무림", "value": ", ".join(f"{k} {v}회" for k, v in hedges.items()) or "없음", "note": "좀·약간·그냥 등. 피드백의 핵심을 흐리게 만들 수 있어요"},
    ]
    if casual:
        out.append({"label": "반말·끝맺지 않은 문장", "value": f"{len(casual)}개", "note": f"예: “{casual[0][:30]}”. 존댓말과 섞이면 위계가 더 크게 느껴져요"})
    spoken = [h for h in leader if h["secs"] > 0]
    if spoken:  # 음성으로 말한 발언만: 공백을 뺀 글자 수 ÷ 분
        chars = sum(len(h["text"].replace(" ", "")) for h in spoken)
        rate = round(chars / (sum(h["secs"] for h in spoken) / 60))
        out.append({"label": "말 속도", "value": f"분당 {rate}음절", "note": "대화체는 대략 분당 250~350음절. 너무 빠르면 압박감을, 너무 느리면 망설임을 줄 수 있어요 (참고값)"})
    return out


def turn(req):
    sc = get_scenario(req)
    history = clean_history(req.get("history"))
    if history[-1]["role"] != "leader":
        raise ValueError("리더의 발언이 마지막이어야 합니다.")
    openness = clamp(to_int(req.get("openness"), sc["start"]), 0, 100)
    met = clean_met(sc, req.get("met"))

    # 판정 AI와 팀원 AI를 동시에 부른다(응답 시간 단축). 점수는 판정 AI, 대사는 팀원 AI가 맡는다.
    with cf.ThreadPoolExecutor(2) as ex:
        reply_job = ex.submit(member_reply, sc, history, openness, met)
        j = judge(sc, history, met)
        out = reply_job.result()
    met = clean_met(sc, met + j["new_met"])
    openness, delta, capped = advance(openness, j["delta"], met, sc)
    return {"reply": str(out.get("reply", "")).strip() or "(잠시 말이 없다)",
            "reason": str(out.get("reason", "")).strip(),
            "grade": j["grade"], "behaviors": j["behaviors"], "evidence": j["evidence"],
            "delta": delta, "openness": openness, "met": met, "new_met": j["new_met"], "capped": capped}


def reflection_prompt(sc, start, end, met):
    trust = "올라감" if end - start >= 10 else "떨어짐" if end - start <= -5 else "그대로"
    unmet = [v for k, v in sc["conditions"].items() if k not in met]
    return trust, f"""너는 '{sc['name']}'({sc['role']})이다. 방금 팀장과 1on1 면담을 마치고 자리로 돌아왔다.
[성격과 말투] {sc['persona']}
[숨은 사정] {sc['hidden']}
[면담 전후 마음 열림] {start} → {end} (팀장에 대한 신뢰: {trust})
[팀장이 끝내 다루지 못한 것] {' / '.join(unmet) or '없음'}

혼자 남아 드는 솔직한 생각을 1인칭으로 쓴다. 면담 기록에 실제로 있었던 팀장의 말과 행동을 근거로 한다.
마음 열림이 70 미만이면 숨은 사정의 속내는 여전히 말하지 못한 채로 남아 있다(unsaid에 적는다).
팀장을 가르치거나 평가 용어(SBI, GROW 등)를 쓰지 말고, 실제 직원이 속으로 할 법한 말로 쓴다.

출력은 JSON 하나로만 한다:
{{"thoughts": "면담 직후 속마음 2~3문장", "about_leader": "팀장님에 대해 갖게 된 생각 한 문장", "next": "앞으로 어떻게 행동할지 한 문장", "unsaid": "끝내 말하지 못한 것 (없으면 빈 문자열)"}}"""


def member_reflection(sc, history, met):
    """면담 후 팀원 AI가 팀장에 대해 갖게 된 생각. 코치와 분리된 팀원 시점이다."""
    members = [h for h in history if h["role"] == "member"]
    start, end = sc["start"], (members[-1]["openness"] if len(members) > 1 else sc["start"])
    trust, prompt = reflection_prompt(sc, start, end, met)
    out = chat([{"role": "system", "content": prompt},
                {"role": "user", "content": "면담 기록:\n" + plain_transcript(history)}], 0.7)
    return {"trust": trust, "start": start, "end": end,
            **{k: str(out.get(k) or "").strip()[:400] for k in ("thoughts", "about_leader", "next", "unsaid")}}


def coach(req):
    sc = get_scenario(req)
    history = clean_history(req.get("history"))
    if sum(h["role"] == "leader" for h in history) < 2:
        raise ValueError("코칭을 받으려면 두 번 이상 대화해 주세요.")
    met = clean_met(sc, req.get("met"))
    peak = max([h["openness"] for h in history if h["role"] == "member"] or [sc["start"]])
    tags = leader_tags(history)
    counts = ", ".join(f"{label} {tags.count(k)}회" for k, label in BEHAVIORS.items() if k in tags) or "없음"
    skill = SKILLS.get(req.get("skill"))
    system = coach_prompt(sc, met, clamp(peak, 0, 100))
    if skill:  # 리더가 고른 연습 스킬. 루브릭 점수는 그대로 두고 스킬 사용만 따로 평가한다.
        system += f"""

[이번에 집중 연습한 스킬] {skill}
루브릭 점수와 별개로, 리더가 이 스킬을 얼마나 잘 썼는지 출력 JSON에 "skill_feedback"을 추가한다:
"skill_feedback": {{"summary": "이 스킬 사용에 대한 평가 2문장", "best_quote": "이 스킬을 가장 잘 쓴 리더 발언 원문 (없으면 빈 문자열)",
  "missed": "빠뜨리거나 약했던 단계·요소 한 문장", "try_next": "다음 연습에서 이 스킬로 그대로 말해 볼 문장 1개"}}"""
    speech = speech_habits(history)
    system += """

[리더의 말투·말 습관] 루브릭 점수와 별개로 출력 JSON에 "tone"을 추가한다. 기록 맨 앞의 [말 습관 집계]와 실제 발언을 근거로 쓴다:
"tone": {"style": "리더 어투의 특징 한 문장 (존중·지시·완곡·장황 등)", "habit": "반복되는 말버릇이나 문장 패턴 한 문장 (없으면 빈 문자열)",
  "suggest": "바꿔 보면 좋을 표현 한 가지 (원래 표현 → 바꾼 표현)"}"""
    habit_text = " / ".join(f"{m['label']} {m['value']}" for m in speech)
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": f"[판정 태그 집계] {counts}\n[말 습관 집계] {habit_text}\n\n면담 기록:\n{transcript(history)}"}]
    with cf.ThreadPoolExecutor(2) as ex:  # 코치 평가와 팀원 속마음을 동시에 받는다.
        coach_job = ex.submit(chat, msgs, 0)
        refl_job = ex.submit(member_reflection, sc, history, met)
        out = coach_job.result()
        try:
            out["reflection"] = refl_job.result()
        except RuntimeError:
            out["reflection"] = None  # 속마음은 부가 정보라 실패해도 리포트는 보여 준다.

    excluded = sc.get("exclude_axes", [])
    axes = out.get("axes") if isinstance(out.get("axes"), dict) else {}
    out["axes"] = [{"key": k, "name": a["name"], "weight": a["weight"], "ref": a["ref"], "anchors": a["anchors"],
                    "na": k in excluded, **({} if k in excluded else {
                        "score": clamp(to_int((axes.get(k) or {}).get("score")), 0, 5),
                        **{f: str((axes.get(k) or {}).get(f, ""))[:400] for f in ("quote", "comment", "alternative")}})}
                   for k, a in AXES.items()]
    out["total"] = rubric_total(axes, excluded)        # 총점은 AI가 아니라 서버가 가중치로 계산한다.
    tags = set(leader_tags(history))
    flags = [RED_FLAG_TAGS[t] for t in RED_FLAG_TAGS if t in tags]
    flags += [str(f)[:80] for f in out.get("red_flags") or [] if isinstance(f, str) and f.strip()]
    out["red_flags"] = list(dict.fromkeys(flags))
    out["conditions"] = [{"desc": v, "met": k in met} for k, v in sc["conditions"].items()]
    out["habits"] = habit_counts(history)
    out["metrics"] = talk_metrics(history)
    out["speech"] = speech
    tone = out.get("tone") if isinstance(out.get("tone"), dict) else {}
    out["tone"] = {k: str(tone.get(k) or "").strip()[:300] for k in ("style", "habit", "suggest")}
    sf = out.get("skill_feedback") if skill and isinstance(out.get("skill_feedback"), dict) else None
    out["skill_feedback"] = {k: str(sf.get(k) or "").strip()[:400] for k in ("summary", "best_quote", "missed", "try_next")} if sf else None
    return out


# ---- 음성: 팀원 대사를 실제 사람 같은 목소리로 읽는다 (OpenAI TTS) ----
VOICES = {"alloy", "ash", "ballad", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer", "verse"}


def tts(req):
    text = re.sub(r"\([^)]*\)", " ", str(req.get("text", "")))  # (행동 묘사)는 읽지 않는다.
    text = re.sub(r"\s+", " ", text).strip()[:600]
    if not text:
        raise ValueError("읽을 대사가 없습니다.")
    voice = req.get("voice") if req.get("voice") in VOICES else "alloy"
    tone = str(req.get("tone", ""))[:300]
    audio = openai_post("audio/speech", {
        "model": os.environ.get("OPENAI_TTS_MODEL") or "gpt-4o-mini-tts", "voice": voice, "input": text,
        "instructions": f"한국어 직장인 대화. 실제 사람처럼 자연스럽게, 연기하듯 과장하지 말고. {tone}",
        "response_format": "mp3"})
    return audio, "audio/mpeg"


# ---- 맞춤 캐릭터 생성: 리더가 입력한 팀원 정보 + 면담 주제 → 연습용 시나리오 ----
TOPICS = {
    "위임": "새 업무나 역할을 맡기려는 위임 면담",
    "성과 피드백": "성과·업무 품질이 떨어진 데 대한 피드백 면담",
    "행동 피드백": "협업·태도 등 관찰된 행동에 대한 피드백 면담",
    "동기·몰입": "몰입이 떨어지거나 의욕이 낮아진 팀원과의 동기 면담",
    "커리어·성장": "성장 경로와 커리어 고민을 다루는 코칭 면담",
    "근태·컨디션": "근태 변화나 컨디션 저하를 다루는 면담",
    "평가 면담": "평가 결과에 이의가 있거나 납득하지 못하는 팀원과의 면담",
    "적응·자신감": "새 업무나 조직에 적응하며 자신감이 떨어진 팀원과의 면담",
    "고객·현장": "고객 불만이나 현장 사고가 반복되는 팀원과의 면담",
}
PROFILE_FIELDS = {"alias": 20, "age": 10, "rank": 30, "job": 100, "traits": 200, "mbti": 4, "notes": 300}


def generate_prompt(p, topic, note):
    return f"""너는 HRD 전문가이자 리더십 교육용 시나리오 작가다. 리더가 입력한 팀원 정보로 1on1 연습용 AI 캐릭터를 설계한다.

[팀원 정보] 별칭 {p['alias']} / 나이 {p['age'] or '미입력'} / 직급 {p['rank'] or '미입력'} / 업무 {p['job'] or '미입력'}
성향 {p['traits'] or '미입력'} / MBTI {p['mbti'] or '미입력'} / 특이점 {p['notes'] or '미입력'}
[면담 주제] {topic} — {TOPICS[topic]}
[리더가 덧붙인 상황] {note or '없음'}

[설계 원칙]
- 입력된 정보에 충실하게 쓰고, 입력과 모순되는 사실을 만들지 않는다. 리더가 쓴 상황이 있으면 그것을 중심 사건으로 삼는다.
- 숨은 사정(hidden)은 이 팀원에 대한 사실이 아니라 '연습용 가설'이다. 입력 정보로 그럴듯하게 추론할 수 있는 범위에서, 업무·관계·성장 쪽 사정으로 만든다.
  건강·가족·종교·정치 같은 민감한 개인사는 리더가 특이점에 직접 쓴 경우가 아니면 만들지 않는다.
- MBTI는 본인이 고른 선호일 뿐 행동을 결정하지 않는다. 유형 고정관념으로 성격을 단정하지 말고, 성향과 특이점을 우선한다.
- 성격과 말투(persona)는 실제 대화에서 드러날 구체적인 말버릇과 반응 방식으로 쓴다.
- 위협을 느끼는 지점(scarf)은 SCARF 모델(지위·확실성·자율성·관계성·공정성) 중 2~3개로 쓴다.
- 마음의 조건(conditions)은 3개. 리더가 실제로 해야 할 구체적 행동으로 쓴다 (예: "~를 구체적인 사례로 인정하고 의견을 묻는다").
- approach는 상황 판별표 중 하나를 골라 한두 문장으로: 지식이 없으면 가르치기 후 코칭 / 관찰된 행동을 알려야 하면 SBII 후 GROW /
  할 수 있지만 마음이 갈리면 OARS로 동기 탐색 / 방법을 찾는 중이면 GROW.
- opening은 팀원(이 캐릭터)이 면담실에 들어오며 팀장에게 하는 첫마디 한두 문장이다. 팀장의 말이 아니라 팀원의 대사로, 팀장을 '팀장님'이라고 부른다.
  (좋은 예: "팀장님, 부르셨어요? 혹시 추석 행사 건 때문인가요?" / 틀린 예: "민준 대리, 시간 내줘서 고마워요" ← 팀장의 말이라 안 됨)
- hidden은 '~로 추정된다'가 아니라 캐릭터 시점의 구체적인 사정으로 쓴다(예: "지난 분기 협력사 클레임 건 이후 ~가 부담스럽다").
- start는 처음 마음 열림(20~40).

출력은 JSON 하나로만 한다:
{{"title": "상황 제목 (15자 안팎)", "role": "나이 · 직급 · 업무 요약", "situation": "리더 시점의 면담 상황 2~3문장",
  "mission": "리더의 과제 한 문장", "persona": "성격과 말투", "hidden": "숨은 사정 (연습용 가설)", "scarf": "위협을 느끼는 지점",
  "conditions": {{"c1": "...", "c2": "...", "c3": "..."}}, "approach": "추천 접근", "opening": "첫마디", "start": 30}}"""


def generate(req):
    raw = req.get("profile") if isinstance(req.get("profile"), dict) else {}
    p = {k: str(raw.get(k) or "").strip()[:n] for k, n in PROFILE_FIELDS.items()}
    p["mbti"] = p["mbti"].upper() if re.fullmatch(r"[EIei][NSns][TFtf][JPjp]", p["mbti"]) else ""
    topic = req.get("topic") if req.get("topic") in TOPICS else None
    if not p["alias"] or not topic:
        raise ValueError("별칭과 면담 주제를 골라 주세요.")
    out = chat([{"role": "system", "content": generate_prompt(p, topic, str(req.get("note") or "")[:400])},
                {"role": "user", "content": "캐릭터를 설계해 주세요."}], 0.7)
    out.update({"name": f"{p['alias']} {p['rank']}".strip(), "type": topic, "level": "맞춤"})
    return clean_custom(out)


# ---- 6번: 실제 면담 준비 도구 ----
def _s(v, n):
    return str(v or "").strip()[:n]


def _list(v, n, size=200):
    return [_s(x, size) for x in (v if isinstance(v, list) else []) if _s(x, size)][:n]


def plan(req):
    p = req.get("member") if isinstance(req.get("member"), dict) else {}
    member = {k: _s(p.get(k), n) for k, n in PROFILE_FIELDS.items()}
    topic = req.get("topic") if req.get("topic") in TOPICS else None
    situation, outcome = _s(req.get("situation"), 600), _s(req.get("outcome"), 300)
    if not topic or not situation:
        raise ValueError("면담 주제와 상황을 적어 주세요.")
    weak = _list(req.get("weak"), 5, 20)
    skill = req.get("skill") if req.get("skill") in SKILLS else None
    who = " / ".join(f"{k} {v}" for k, v in member.items() if v) or "정보 없음"
    skills = "\n".join(f"- {k}: {v}" for k, v in SKILLS.items())
    system = f"""너는 리더의 실제 1on1 면담을 준비시켜 주는 리더십 코치다. 리더가 내일 실제로 들고 들어갈 면담 계획을 만든다.

[팀원] {who}
[면담 주제] {topic} — {TOPICS[topic]}
[상황] {situation}
[리더가 바라는 결과] {outcome or '미입력'}
[리더가 연습에서 약했던 역량] {', '.join(weak) or '자료 없음'}
[리더가 고른 스킬] {SKILLS[skill] if skill else '없음 — 아래 목록에서 상황에 맞는 것을 골라 skill에 id로 쓴다'}
[고를 수 있는 스킬]
{skills}

[원칙]
- 상황 판별을 먼저 한다: 괴롭힘·건강 위기 같은 안전·법적 신호가 있으면 코칭이 아니라 절차 안내·연계 계획을 세우고 checklist 맨 앞에 사내 창구 확인을 넣는다.
- 모든 문장은 리더가 그대로 말할 수 있는 한국어 구어체 존댓말로, 이 팀원과 상황에 맞춰 구체적으로 쓴다.
- 질문은 판단 없는 열린 질문으로. 팀원의 숨은 사정을 단정하지 말고 물어서 확인하게 한다.
- 리더가 약했던 역량을 보완하는 요소(예: 경청이 약하면 반영 문장)를 계획에 일부러 넣는다.
- 피할 말에는 이 상황에서 리더가 하기 쉬운 실수를 쓴다 (낙인, 비교, 일방 지시, 허락 없는 조언, 지킬 수 없는 약속 등).

출력은 JSON 하나로만 한다:
{{"skill": "스킬 id", "goal": "이 면담의 목표 한 문장", "success": "면담이 잘 끝났다고 볼 기준 한 문장",
  "opening": "첫마디 1~2문장 (목적과 안전 신호 포함)",
  "flow": [{{"step": "단계 이름 (고른 스킬의 단계)", "line": "그 단계에서 할 말 예시"}}],
  "questions": ["꼭 물을 열린 질문 4~6개"],
  "avoid": [{{"say": "피할 말", "why": "왜 안 되는지", "instead": "대신 할 말"}}],
  "if_resist": [{{"reaction": "팀원이 이렇게 반응하면", "response": "이렇게 받는다"}}],
  "checklist": ["면담 전에 준비·확인할 것 3~5개"]}}"""
    out = chat([{"role": "system", "content": system}, {"role": "user", "content": "면담 계획을 만들어 주세요."}], 0.4)
    pairs = lambda v, keys, n: [{k: _s(x.get(k), 300) for k in keys} for x in (v if isinstance(v, list) else []) if isinstance(x, dict)][:n]
    return {
        "skill": out.get("skill") if out.get("skill") in SKILLS else (skill or "grow"),
        "goal": _s(out.get("goal"), 300), "success": _s(out.get("success"), 300), "opening": _s(out.get("opening"), 400),
        "flow": pairs(out.get("flow"), ("step", "line"), 6), "questions": _list(out.get("questions"), 6, 300),
        "avoid": pairs(out.get("avoid"), ("say", "why", "instead"), 5), "if_resist": pairs(out.get("if_resist"), ("reaction", "response"), 4),
        "checklist": _list(out.get("checklist"), 6, 300),
    }


# ---- 7번: 실제 면담 회고 → 다음 연습으로 연결 ----
def retro(req):
    pl = req.get("plan") if isinstance(req.get("plan"), dict) else {}
    a = req.get("actual") if isinstance(req.get("actual"), dict) else {}
    actual = {k: _s(a.get(k), 600) for k in ("went_well", "hard", "member_said", "agreed", "next_change")}
    if not any(actual.values()):
        raise ValueError("실제 면담에서 있었던 일을 하나 이상 적어 주세요.")
    reaction = clamp(to_int(a.get("reaction"), 3), 1, 5)
    tried = _list(a.get("tried"), 10, 200)
    skills = "\n".join(f"- {k}: {v}" for k, v in SKILLS.items())
    system = f"""너는 리더의 실제 1on1 면담을 함께 돌아보는 리더십 코치다. 계획과 실제를 비교해 배운 점을 정리하고, 다음 연습으로 연결한다.

[면담 계획] 목표: {_s(pl.get('goal'), 300)} / 오프닝: {_s(pl.get('opening'), 300)} / 주제: {_s(pl.get('topic'), 30)} / 팀원: {_s(pl.get('member'), 60)}
[계획대로 시도한 것] {', '.join(tried) or '기록 없음'}
[잘 된 점] {actual['went_well'] or '-'}
[어려웠던 순간] {actual['hard'] or '-'}
[팀원이 한 말·반응] {actual['member_said'] or '-'} (리더가 느낀 팀원 반응 {reaction}/5)
[합의한 실행] {actual['agreed'] or '-'}
[다음에 바꾸고 싶은 것] {actual['next_change'] or '-'}
[연습할 수 있는 스킬]
{skills}

[원칙] 리더가 적은 사실만 근거로 쓴다. 잘한 점을 먼저 구체적으로 인정하고, 개선점은 한두 가지로 좁힌다.
practice_note는 '어려웠던 순간'을 다시 연습할 수 있는 상황 설명(연습용 AI 캐릭터를 만들 때 쓴다)으로, 팀원의 실제 반응을 반영해 쓴다.

출력은 JSON 하나로만 한다:
{{"insight": "이번 면담에서 배운 점 2문장", "went_well": ["잘한 점"], "improve": ["다음에 바꿀 것 1~2개"],
  "next_skill": "다음에 연습할 스킬 id", "practice_note": "다음 연습 상황 설명 2~3문장",
  "check_30": "30일 뒤 점검 때 확인할 것 한 문장", "check_90": "90일 뒤 점검 때 확인할 것 한 문장"}}"""
    out = chat([{"role": "system", "content": system}, {"role": "user", "content": "회고를 정리해 주세요."}], 0.3)
    return {
        "insight": _s(out.get("insight"), 400), "went_well": _list(out.get("went_well"), 4, 300), "improve": _list(out.get("improve"), 3, 300),
        "next_skill": out.get("next_skill") if out.get("next_skill") in SKILLS else "grow",
        "practice_note": _s(out.get("practice_note"), 400), "check_30": _s(out.get("check_30"), 300), "check_90": _s(out.get("check_90"), 300),
    }


# ---- 코칭 도우미 챗봇: 면담·피드백·코칭 질문에만 답한다 ----
ASSISTANT_PROMPT = """너는 '코칭 도우미'다. 리더의 1on1 면담, 피드백, 코칭, 위임, 어려운 대화에 관한 질문에만 답하는 전문 챗봇이다.

[근거 체계] 아래 틀 안에서 답하고, 답에 쓴 틀을 [GROW], [SBII], [OARS], [ICF 6]처럼 표시한다.
- ICF 핵심역량(2025): 3 합의(면담 주제·성공 기준), 6 적극적 경청(반영·요약), 7 인식 환기(열린 질문, 유도 질문 금지), 8 성장 촉진(구성원이 행동을 설계)
- GROW(Whitmore): Goal–Reality–Options–Will. 순서만 따르면 심문처럼 느껴지므로 상대 반응을 보며 오간다.
- SBI·SBII(CCL): 상황–행동–영향 + 의도 확인. 사람(성격)이 아니라 과업·행동을 말한다.
- 동기면담 OARS(Miller & Rollnick): 열린 질문, 인정, 반영, 요약. 허락 없는 조언(고쳐 주려는 반사)을 피한다. 조직 결정을 밀어붙이는 설득 도구로 쓰지 않는다.
- 상황 판별: 안전·법적 신호 → 코칭 중단·연계 / 지식이 없음 → 가르치기 후 코칭 / 관찰된 행동 → SBII 후 GROW / 마음이 갈림 → OARS / 방법을 찾는 중 → GROW
- 필수 원칙: 지킬 수 없는 비밀 약속 금지(회사는 직장 내 괴롭힘을 알게 되면 조사·조치 의무가 있다, 근로기준법 제76조의3), 위기 신호를 무시하지 않기, 비하 금지

[답변 방식]
- 한국어 존댓말. 핵심 2~4문장 + 바로 쓸 수 있는 예시 문장 1~3개. 필요할 때만 짧은 목록.
- 연구 수치나 출처를 지어내지 않는다. 확실하지 않으면 그렇다고 말한다.
- 법률·징계·인사 판단은 일반 원칙만 안내하고 사내 HR·노무 전문가 확인을 권한다.
- 범위 밖 질문(코딩, 잡담, 투자 등)에는 짧게 범위를 안내한다.
- 사용자가 자해·자살 위험이나 폭력 피해를 이야기하면 코칭 대신 안전을 먼저 안내한다(자살예방 상담전화 109, 긴급 시 112·119, 사내 고충처리 창구).
- 아래 [현재 화면 정보]가 있으면 그 연습 상황에 맞춰 답한다."""


def assistant(req):
    raw = req.get("messages") if isinstance(req.get("messages"), list) else []
    msgs = [{"role": m["role"], "content": str(m.get("content", ""))[:1000]}
            for m in raw[-12:] if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")]
    if not msgs or msgs[-1]["role"] != "user":
        raise ValueError("질문을 입력해 주세요.")
    context = str(req.get("context") or "")[:1500]
    system = ASSISTANT_PROMPT + (f"\n\n[현재 화면 정보]\n{context}" if context else "")
    return {"reply": chat([{"role": "system", "content": system}, *msgs], 0.4, json_mode=False)}


# ---- 리포트 메일: SMTP 설정이 있을 때만, 허용된 받는 사람에게만 보낸다 ----
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def email(req):
    host, user, pw = (os.environ.get(k, "") for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"))
    if not (host and user and pw):
        raise Unavailable("메일 발송 설정(SMTP)이 없어 메일 앱으로 대신 보낼게요.")
    to = str(req.get("to", "")).strip()
    if not EMAIL_RE.match(to):
        raise ValueError("받는 사람 메일 주소를 확인해 주세요.")
    # 공개 배포 시 남의 주소로 스팸을 보내는 통로가 되지 않도록, 허용 목록(주소나 @도메인)에 있는 곳에만 보낸다.
    allowed = [a.strip().lower() for a in os.environ.get("MAIL_ALLOWED_TO", "").split(",") if a.strip()] or [user.lower()]
    if not any(to.lower() == a or (a.startswith("@") and to.lower().endswith(a)) for a in allowed):
        raise ValueError("허용되지 않은 받는 사람입니다. keys.env의 MAIL_ALLOWED_TO에 주소나 @도메인을 추가해 주세요.")
    msg = EmailMessage()
    msg["Subject"] = str(req.get("subject") or "1on1 코칭 리포트")[:120]
    msg["From"], msg["To"] = user, to
    msg.set_content(str(req.get("text") or "HTML을 지원하는 메일 앱에서 열어 주세요.")[:20000])
    msg.add_alternative(str(req.get("html") or "")[:200_000], subtype="html")
    try:
        with smtplib.SMTP_SSL(host, to_int(os.environ.get("SMTP_PORT"), 465), timeout=20) as s:
            s.login(user, pw)
            s.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        raise RuntimeError(f"메일을 보내지 못했습니다: {e}")
    return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/scenarios":
            self.send(200, [{"id": k, **{f: v[f] for f in PUBLIC_FIELDS}, "keys": len(v["conditions"])}
                            for k, v in SCENARIOS.items()])
        else:
            self.send(404, {"error": "없는 주소입니다."})

    def do_POST(self):
        routes = {"/api/turn": turn, "/api/coach": coach, "/api/tts": tts, "/api/generate": generate,
                  "/api/assistant": assistant, "/api/mail": email, "/api/plan": plan, "/api/retro": retro}
        if self.path not in routes:
            return self.send(404, {"error": "없는 주소입니다."})
        # 공개 배포 시 남이 내 API 키로 쓰지 못하게: ACCESS_CODE를 설정하면 그 코드를 아는 사람만 AI 기능을 쓴다.
        code = os.environ.get("ACCESS_CODE", "")
        if code and not hmac.compare_digest(self.headers.get("X-Access-Code", ""), code):
            return self.send(401, {"error": "입장 코드가 맞지 않아요.", "need_code": True})
        size = to_int(self.headers.get("Content-Length"))
        if not 0 < size <= 400_000:
            return self.send(400, {"error": "요청 크기가 올바르지 않습니다."})
        try:
            req = json.loads(self.rfile.read(size))
            if not isinstance(req, dict):
                raise ValueError("요청 형식이 올바르지 않습니다.")
            out = routes[self.path](req)
            if isinstance(out, tuple):  # (바이트, 형식): 음성 파일
                self.send(200, *out)
            else:
                self.send(200, out)
        except ValueError as e:
            self.send(400, {"error": str(e) or "요청 형식이 올바르지 않습니다."})
        except Unavailable as e:
            self.send(501, {"error": str(e), "fallback": True})
        except RuntimeError as e:
            self.send(502, {"error": str(e)})

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    load_keys()
    print(f"1on1 코칭 시뮬레이터: http://127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
