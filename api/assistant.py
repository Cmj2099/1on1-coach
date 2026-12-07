# Vercel 함수: /api/assistant. 실제 처리는 프로젝트 루트의 app.py가 한다.
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import Handler  # noqa: E402


class handler(Handler):  # Vercel은 파일 안에 직접 정의된 이름 handler를 찾는다(import 별칭은 인식 못 함).
    pass
