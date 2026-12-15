# 운영 전환 런북 (Streamlit → FastAPI + Worker + React)

> **상태: 초안. 실행하지 않음.** main 병합, push, 운영 배포는 사용자의 명시적 승인 후에만 진행합니다.
> 배포 파일 초안은 `deploy/`에 있습니다(README 참고).

## 0. 반드시 먼저 알아야 할 것
- **main 병합은 곧 배포입니다.** 현행 `.github/workflows/deploy.yml`은 main에 push되면 서버에서 `git reset --hard origin/main`을 실행하고 `insight-pipeline.service`(Streamlit)를 재시작합니다.
  - 이 브랜치를 그대로 병합하면 Streamlit이 새 코드로 재시작됩니다. app.py와 Frozen 로직은 바뀌지 않았으므로(check_frozen 확인) 레거시 앱은 계속 동작합니다. 신규 스택은 아래 절차를 거치기 전까지 실행되지 않습니다.
  - 의도치 않은 재시작을 피하려면 병합 **전에** workflow를 비활성화하거나 `deploy/github-deploy.yml.draft`로 교체할지 결정하세요.
- 신규 스택과 레거시는 **같은 DB와 Chroma를 함께 쓸 수 있습니다**(추가만 하는 스키마 변경, 같은 doc id 규칙). 롤백할 때 데이터를 되돌릴 필요가 없습니다.
- 병행 운영 중 주의할 점:
  - 레거시에서 재분석하거나 삭제하면 FTS 인덱스가 다시 어긋날 수 있습니다(ADR-013). 전환 후에는 레거시 UI를 닫는 것을 권장합니다.
  - `hidden_videos`는 영상 단위 전역 UNIQUE입니다(ADR-016).
  - 신규 세션 쿠키는 httpOnly라서, 레거시 UI는 별도로 로그인해야 합니다(ADR-014).
- Google OAuth redirect URI는 **바꿀 필요가 없습니다.** 신규 앱도 사이트 루트(`https://<도메인>`)로 돌아옵니다.

## 1. 사전 점검 (서버, 읽기만)
```bash
python3 --version            # 3.12 이상이어야 함 (retrieval.py가 PEP 701 문법 사용). 미만이면 3.12 venv 재생성 필요
ls /home/ubuntu/YoutubeSummary/{config.json,client_secret.json,insights.db,chroma_db}
df -h /home/ubuntu           # DB(약 220MB)와 chroma_db(약 220MB) 백업 공간
sudo nginx -t
systemctl status insight-pipeline.service --no-pager
```
- `venv/bin/pip show chromadb`: 로컬 검증 버전은 1.5.9입니다. 서버 버전이 다르면 Chroma 서버 모드와 데이터 형식의 호환성을 먼저 확인하세요.

## 2. 백업 (서비스 가동 중 가능)
```bash
cd /home/ubuntu/YoutubeSummary && mkdir -p backups
TS=$(date +%Y%m%d_%H%M%S)
venv/bin/python -c "import sqlite3,sys; s=sqlite3.connect('insights.db'); d=sqlite3.connect(sys.argv[1]); s.backup(d)" backups/insights_$TS.db
tar czf backups/chroma_db_$TS.tgz chroma_db
cp config.json backups/config_$TS.json
```

## 3. 코드 반영과 설치
1. (승인 후) main 병합 → 현행 workflow가 코드를 받아 Streamlit을 재시작합니다(0절 참고). 수동으로 하려면 `git fetch && git reset --hard origin/main`.
2. `venv/bin/pip install -r requirements.txt`
3. 프론트 빌드: CI 산출물을 업로드하거나, 서버에 Node 18 이상이 있으면 `cd frontend && npm ci && npm run build`.
4. 환경 파일: `sudo mkdir -p /etc/insight-pipeline && sudo cp deploy/insight.env.example /etc/insight-pipeline/insight.env` → `<도메인>` 수정 → `sudo chmod 640`, `sudo chown root:ubuntu`.

## 4. 전환 (다운타임: 수십 초~수 분)
1. 레거시 중지: `sudo systemctl stop insight-pipeline.service`
   - 마이그레이션이 레거시의 쓰기와 겹치지 않도록 먼저 중지합니다.
2. 스키마 마이그레이션(1회, 멱등): `APP_ENV=production venv/bin/python -m backend.core.migrations`
   - 운영 사본(220MB)에서 측정한 시간: 로컬 8.2초(v5 FTS 재구축 7.4초, 인덱스 0.6초). VM에서는 수 배 걸릴 수 있습니다.
   - API와 Worker가 기동하면서 동시에 마이그레이션을 시도해도, 락 대기와 재확인 덕분에 1회만 적용됩니다(ADR-018). 그래도 미리 실행해 두는 것을 권장합니다.
3. 서비스 설치·기동:
   ```bash
   sudo cp deploy/systemd/insight-{chroma,api,worker}.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now insight-chroma.service insight-api.service insight-worker.service
   ```
4. Nginx: 기존 사이트 설정을 백업한 뒤(`sudo cp /etc/nginx/sites-available/<현재> ~/nginx_backup_$TS.conf`), `deploy/nginx/insight-pipeline.conf`의 location 블록으로 교체합니다. Certbot ssl_* 줄은 유지하고 → `sudo nginx -t && sudo systemctl reload nginx`.
5. 레거시 자동 기동 해제(롤백용으로 남겨 둠): `sudo systemctl disable insight-pipeline.service`

## 5. 검증
```bash
curl -fsS http://127.0.0.1:8000/api/health        # {"ok":true,"env":"production","llm_mode":"live"}
curl -fsS https://<도메인>/api/health
journalctl -u insight-api -u insight-worker -u insight-chroma --since "10 min ago" --no-pager | tail -50
```
브라우저에서 확인할 항목:
- [ ] Google 로그인. 기존 `login_session_id` 쿠키가 있으면 바로 로그인됩니다.
- [ ] 사이드바 오늘/금주/과거 개수가 레거시와 같은지
- [ ] 분석 상세, 읽음 처리
- [ ] URL 분석 1건 → 진행 표시 → 사이드바 반영. 위키 추출과 RAG 검색에도 나타나는지
- [ ] 구독 피드 첫 로딩(백그라운드 갱신) → 분석 버튼
- [ ] RAG 질문 → 단계 표시 → 답변 스트리밍 → 참고 자료
- [ ] 위키, 주식(📥 수집 1종목), 컨센서스, 신문, 요약 화면
- [ ] Worker 로그에서 주식 수집 스케줄러 등록(평일 18:00)을 확인합니다 (systemd 타이머가 아니라 Worker 내부 APScheduler).

## 6. 롤백 (데이터 복구 불필요)
```bash
sudo systemctl stop insight-api.service insight-worker.service insight-chroma.service
sudo cp ~/nginx_backup_$TS.conf /etc/nginx/sites-available/<현재> && sudo nginx -t && sudo systemctl reload nginx
sudo systemctl enable --now insight-pipeline.service
```
- 신규 스택이 추가한 테이블과 컬럼(jobs, feed_cache, schema_migrations, sessions.user_id/last_seen_at, 인덱스)은 레거시 동작에 영향을 주지 않습니다. 신규 스택이 쓴 DB에서 레거시 전 메뉴가 오류 없이 렌더링되는 것을 확인했습니다(BENCHMARK 6.5).
- DB 자체가 손상된 경우에만 2절의 백업으로 복원하세요(서비스를 모두 중지한 뒤).

## 7. 전환 후 정리 (선택, 안정화 이후)
- `.github/workflows/deploy.yml`을 `deploy/github-deploy.yml.draft` 내용으로 교체합니다. 이 초안은 GitHub `production` 환경에 수동 승인을 두는 것을 권장합니다.
- 레거시 서비스 유닛과 Streamlit 의존성 제거는 별도 작업으로 진행합니다.
