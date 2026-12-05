# Vercel 함수: /api/assistant. 실제 처리는 프로젝트 루트의 app.py가 한다.
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import Handler as handler  # noqa: E402,F401  Vercel은 이름이 handler인 클래스를 찾는다.
