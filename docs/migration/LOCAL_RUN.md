# 로컬 비교 실행 (테스트 DB 사본 전용)

운영 데이터·원격 서버와 무관합니다. `data/test`(원본 사본)에서 만든 `data/run`(신규 스택)과 `data/bench_legacy`(레거시, 별도 사본)를 씁니다. 둘은 DB·Chroma가 서로 다릅니다.

| 대상 | URL | 비고 |
|---|---|---|
| 신규 (React) | http://localhost:5173 | `🧪 개발용 로그인 (user 1 = DD)` 버튼 |
| 레거시 (Streamlit) | http://localhost:8501 | OAuth 건너뛰고 user 1로 시작(`scripts/legacy_launch.py`, app.py 무수정). YouTube 호출이 필요한 구독 피드는 동작하지 않음 |
| API | http://127.0.0.1:8000/api/docs | 개발 모드 문서 |
| Chroma 서버 | 127.0.0.1:8001 | `data/run/chroma_db` 단일 소유 |

```powershell
powershell -File scripts/local-stack.ps1 start -Legacy   # 기동 (이미 떠 있으면 건너뜀)
powershell -File scripts/local-stack.ps1 status          # 프로세스·포트·health
powershell -File scripts/local-stack.ps1 stop            # 기록된 프로세스만 종료
powershell -File scripts/local-stack.ps1 restart -Legacy
powershell -File scripts/local-stack.ps1 reset-data      # 중지 후 data/run 을 원본 사본에서 새로 만듦
```
로그: `data/run/logs/*.log`

## 테스트 계정
- 신규: 개발용 로그인(`DEV_LOGIN=1`, production에서는 무시됨). 사용자 id 1=DD, 2=D D. 다른 사용자로 보려면 `POST /api/auth/dev-login {"user_id":2}` 또는 사용자 테이블의 id를 쓰세요.
- 허용 계정 목록은 비운영이라 비어 있으면 모두 허용입니다(운영은 `ALLOWED_CHANNEL_IDS` 필수).
- 실제 Google 로그인은 로컬에 `client_secret.json`·등록된 redirect URI(localhost:5173)가 없어 사용할 수 없습니다.

## 실제 Gemini 호출
`LLM_MODE=live`이지만 자동 호출은 없습니다(Worker는 `--no-scheduler`). **분석 시작, RAG 질문, 신문 발행, 위키 재추출, 분석 직후 위키 추출·임베딩**을 직접 실행할 때만 호출됩니다. 신규·레거시 모두 `config.json`의 키를 씁니다.
