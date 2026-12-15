"""레거시 Streamlit 로컬 비교용 런처 (app.py는 수정하지 않음).
OAuth 로그인을 건너뛰고 테스트 사용자(user 1)로 시작. YouTube 구독 피드 등 실제 Google 호출이 필요한 기능은 동작하지 않음."""
import runpy
import streamlit as st
st.session_state.setdefault("user_credentials", '{"token": "bench-token", "refresh_token": "bench-refresh", "client_id": "bench.apps.googleusercontent.com", "client_secret": "bench", "token_uri": "https://oauth2.googleapis.com/token", "scopes": ["https://www.googleapis.com/auth/youtube.readonly"], "expiry": "2099-01-01T00:00:00Z"}')
st.session_state.setdefault("user_info", {"user_id": 1, "channel_id": "local-test", "name": "DD(레거시 비교)", "profile_image": ""})
runpy.run_path("app.py", run_name="__main__")
