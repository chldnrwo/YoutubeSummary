# 운영 전환 런북 (Streamlit → FastAPI + Worker + React)

> **상태: 초안. 실행하지 않음.** main 병합, push, 운영 배포는 사용자의 명시적 승인 후에만 진행합니다.
> 배포 파일 초안은 `deploy/`에 있습니다(README 참고).

## 0. 반드시 먼저 알아야 할 것
- **병합과 배포를 분리했습니다.** 이 브랜치의 `.github/workflows/deploy.yml`은 **수동 실행(`workflow_dispatch`) 전용**이고, main 병합·push는 `ci.yml`(테스트·Frozen 검사·프론트 빌드)만 실행합니다. 배포하려면 Actions 탭에서 deploy를 직접 실행하고 `confirm`에 `DEPLOY`를 입력해야 합니다.
  - push 이벤트는 푸시된 커밋의 워크플로 정의를 사용하므로, 이 브랜치를 병합한 push 자체는 배포를 일으키지 않습니다(그 전까지 main의 구 정의는 push 시 자동 배포하므로, **이 브랜치가 병합되기 전에는 main에 다른 변경을 push하지 마세요**).
  - **사용자 설정 필요**: GitHub 저장소 Settings → Environments → `production`에 **Required reviewers**를 지정해야 배포 승인 게이트가 작동합니다. 지정하지 않으면 `DEPLOY` 입력만으로 실행됩니다.
- 신규 스택과 레거시는 **같은 DB·Chroma 데이터 형식을 공유**합니다(추가만 하는 스키마 변경, 같은 doc id 규칙). 롤백할 때 데이터를 되돌릴 필요가 없습니다. 단 **두 시스템을 동시에 실행하지 않습니다**:
  - 레거시는 `chroma_db` 디렉터리를 `PersistentClient`로 직접 열고, 신규는 Chroma 서버가 그 디렉터리를 소유합니다. 동시에 열면 HNSW/메타데이터가 어긋나 쓰기가 유실될 수 있습니다(ADR-011, M3).
  - systemd 유닛에 `Conflicts=insight-pipeline.service`를 걸어 두어, 어느 쪽을 시작하든 다른 쪽이 멈춥니다. 병행 "시험 운영"은 하지 않고 **전환 → (문제 시) 롤백**의 순차 절차만 씁니다.
  - 레거시에서 재분석하거나 삭제하면 FTS가 어긋납니다(ADR-013). 그래서 전환·롤백 직후 정합성 점검(아래 4·6절)을 반드시 실행합니다.
- 쿠키(ADR-019, H3): 신규 로그인은 `ip_session`(httpOnly)을 쓰고, 레거시 `login_session_id`는 읽기만 합니다. 롤백해도 레거시 UI는 자기 쿠키로 계속 동작하며 로그인 루프가 생기지 않습니다. 전환 직후에는 신규 UI에서 새로 로그인하면 됩니다(레거시에서 로그인했던 브라우저는 그대로 로그인 상태).
- `hidden_videos`는 v8 마이그레이션으로 사용자별 UNIQUE가 되었습니다(ADR-019).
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
5. **접근 제어 설정 (L8)**: `ADMIN_CHANNEL_IDS`(전역 팩트시트를 수정할 채널 ID, 쉼표 구분)를 **직접** 채웁니다(임의로 정하지 않았음). 비워 두면 아무도 팩트시트를 수정할 수 없습니다. `ALLOWED_CHANNEL_IDS`는 선택이며 비어 있으면 모두 로그인할 수 있습니다 — 이 경우 Google Cloud 콘솔의 OAuth 동의 화면이 "테스트" 상태이고 테스트 사용자만 등록돼 있는지 확인하세요("프로덕션" 게시 시 누구나 로그인하므로 목록을 채우세요). 채널 ID는 `sqlite3 insights.db "select id,name,channel_id from users"`로 확인합니다. 설정 후 `/api/health`의 `access_configured`(= 관리자 설정 여부)를 확인하세요.

## 4. 전환 (다운타임: 수십 초~수 분)
1. 레거시 중지: `sudo systemctl stop insight-pipeline.service`
   - 마이그레이션이 레거시의 쓰기와 겹치지 않도록 먼저 중지합니다.
2. 스키마 마이그레이션(1회, 멱등): `APP_ENV=production venv/bin/python -m backend.core.migrations`
   - 운영 사본(220MB)에서 측정한 시간: 로컬 8.2초(v5 FTS 재구축 7.4초, 인덱스 0.6초). VM에서는 수 배 걸릴 수 있습니다. v7(RAG 인용 컬럼)과 v8(hidden_videos 재구성)은 수 ms입니다.
   - API와 Worker가 기동하면서 동시에 마이그레이션을 시도해도, 락 대기와 재확인 덕분에 1회만 적용됩니다(ADR-018). 그래도 미리 실행해 두는 것을 권장합니다.
3. **정합성 점검(전환 직전, 레거시 정지 상태)**: 레거시가 FTS를 갱신하지 않았을 수 있으므로 점검하고 복구합니다. 서비스가 모두 멈춘 상태에서 Chroma는 로컬 디렉터리를 직접 엽니다(`CHROMA_HOST` 미설정).
   ```bash
   cd /home/ubuntu/YoutubeSummary && set -a && . /etc/insight-pipeline/insight.env && set +a && unset CHROMA_HOST
   venv/bin/python -m backend.tools.check_consistency                       # 점검만 (0=정합)
   venv/bin/python -m backend.tools.check_consistency --fix-fts --fix-chroma-extra   # 복구(외부 API 호출 없음)
   ```
   빠진 Chroma 문서는 서비스 기동 후 `--enqueue-missing`으로 작업을 등록하면 Worker가 임베딩합니다(Gemini 임베딩 호출이 발생하므로 건수를 먼저 확인).
4. 서비스 설치·기동:
   ```bash
   sudo cp deploy/systemd/insight-{chroma,api,worker}.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now insight-chroma.service insight-api.service insight-worker.service
   ```
5. Nginx: 기존 사이트 설정을 백업한 뒤(`sudo cp /etc/nginx/sites-available/<현재> ~/nginx_backup_$TS.conf`), `deploy/nginx/insight-pipeline.conf`의 location 블록으로 교체합니다. Certbot ssl_* 줄은 유지하고 → `sudo nginx -t && sudo systemctl reload nginx`.
6. 레거시 자동 기동 해제(롤백용으로 남겨 둠): `sudo systemctl disable insight-pipeline.service`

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
- [ ] Worker 로그에서 주식 수집 스케줄러 등록(평일 18:00)을 확인합니다 (systemd 타이머가 아니라 Worker 내부 APScheduler). 18:00 이후에 재시작하면 당일 수집이 자동으로 보정 등록됩니다.
- [ ] 관리자가 아닌 계정은 팩트시트를 수정할 수 없는지 (`ALLOWED_CHANNEL_IDS`를 지정했다면 허용되지 않은 계정의 로그인 거부도)
- [ ] `sudo systemctl stop insight-worker` 후 로그에 "대기열로 반환"이 남고 작업이 재기동 후 이어지는지 (TimeoutStopSec=150 > 유예 120초)

## 6. 롤백 (데이터 복구 불필요, 정합성 점검 필요)
```bash
sudo systemctl stop insight-api.service insight-worker.service insight-chroma.service
sudo cp ~/nginx_backup_$TS.conf /etc/nginx/sites-available/<현재> && sudo nginx -t && sudo systemctl reload nginx
# 레거시 기동 전에 정합성 점검 (신규가 쓴 FTS·Chroma를 레거시가 그대로 읽음). 서비스가 모두 멈춘 상태, CHROMA_HOST 해제
cd /home/ubuntu/YoutubeSummary && set -a && . /etc/insight-pipeline/insight.env && set +a && unset CHROMA_HOST
venv/bin/python -m backend.tools.check_consistency || venv/bin/python -m backend.tools.check_consistency --fix-fts --fix-chroma-extra
sudo systemctl enable --now insight-pipeline.service
```
- 신규 유닛의 `Conflicts=`로 레거시를 시작하면 신규 스택이 멈추지만, 위처럼 명시적으로 먼저 멈추세요.
- 쿠키: 롤백해도 레거시는 자신의 `login_session_id` 쿠키를 그대로 씁니다. 신규가 심은 `ip_session`은 레거시가 무시하므로 충돌이 없습니다.
- 레거시 운영 중 재분석·삭제를 했다면 **다시 전환하기 전에** 위 점검 명령을 한 번 더 실행하세요.
- 신규 스택이 추가한 테이블과 컬럼(jobs, feed_cache, schema_migrations, sessions.user_id/last_seen_at, 인덱스)은 레거시 동작에 영향을 주지 않습니다. 신규 스택이 쓴 DB에서 레거시 전 메뉴가 오류 없이 렌더링되는 것을 확인했습니다(BENCHMARK 6.5).
- DB 자체가 손상된 경우에만 2절의 백업으로 복원하세요(서비스를 모두 중지한 뒤).

## 7. 전환 후 정리 (선택, 안정화 이후)
- 배포는 이미 수동 실행 전용(`deploy.yml`, `target=new`)입니다. `production` 환경의 Required reviewers 지정을 확인하세요.
- 레거시 서비스 유닛과 Streamlit 의존성 제거는 별도 작업으로 진행합니다.

## 8. 프론트 배포 (dist 커밋 방식)
서버에 Node가 없어 `frontend/dist`를 git에 포함합니다(사용자 결정). 프론트 소스를 고치면 `cd frontend && npm run build` 후 `dist`를 함께 커밋해야 서버(`git pull`)에 반영됩니다. 빌드를 잊으면 서버 화면이 옛 버전으로 남습니다.
