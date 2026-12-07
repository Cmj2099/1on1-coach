# 1on1 코칭 시뮬레이터

리더가 AI 팀원과 위임·피드백 면담을 미리 연습하고, 면담이 끝나면 코칭 리포트를 받는 웹앱입니다.

- **면담:** 팀원 AI가 리더의 말에 따라 마음을 열거나 닫습니다(표정·목소리·마음 열림 게이지). 말하기 전 체크 패널이 지금 쓸 기법을 알려 줍니다.
- **코칭:** ICF 핵심역량 기반 5축 루브릭(합의·경청·질문·피드백·실행)으로 100점 환산, 근거 발언과 대안 문장, 면담 후 팀원의 속마음.
- **반복 연습:** 기록 저장, 지난번과 비교, 내 성장 그래프, 발언 직전으로 돌아가 다시 말하기.
- **우리 팀:** 팀원 정보(별칭·직급·성향 등)로 맞춤 연습 캐릭터 생성. 정보는 브라우저에만 저장됩니다.
- **코칭 도우미:** 면담·피드백·코칭 질문에 답하는 챗봇.

AI 역할을 나눴습니다: 판정 AI(발언 판정) · 팀원 AI(연기) · 코치 AI(평가). 근거는 ICF 핵심역량(2025), GROW(Whitmore), SBI·SBII(CCL), 동기면담 OARS(Miller & Rollnick)이며, 판정 정확도와 채점 일관성 측정 결과는 `eval/`에 있습니다. 점수는 연습용 참고치이며 인사평가에 쓰지 않습니다.

## 로컬 실행

Python 3 표준 라이브러리만 씁니다.

```bash
cp keys.env.example keys.env   # OPENAI_API_KEY 입력 (메일 발송은 선택)
./run.sh                       # http://127.0.0.1:8780
python3 test_app.py            # AI 호출 없는 셀프 체크
```

## Vercel 배포

이 저장소를 Vercel에서 Import하면 `index.html`은 정적 페이지로, `api/*.py`는 Python 함수로 배포됩니다.
Vercel 프로젝트의 Environment Variables에 `OPENAI_API_KEY`를 넣습니다(메일 발송은 `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_ALLOWED_TO`).
공개 주소로 배포할 때는 `ACCESS_CODE`(입장 코드)를 함께 넣으세요. 설정하면 그 코드를 아는 사람만 AI 기능을 쓸 수 있어 API 요금이 새지 않습니다.
main 브랜치에 push하면 자동으로 다시 배포됩니다.
