# 배포 파일 초안 (Step 7) — **아직 적용하지 않음**

이 디렉터리의 파일은 신규 스택(FastAPI + Worker + Chroma 서버 + React 정적 파일)을 운영 서버에 올리기 위한 **초안**입니다.
적용 절차와 롤백은 `docs/migration/RUNBOOK.md`를 따릅니다. 사용자의 명시적 승인 전에는 서버에 복사·적용하지 않습니다.

| 파일 | 용도 |
|---|---|
| `systemd/insight-chroma.service` | Chroma 서버 (127.0.0.1:8001, 단일 소유자 — ADR-011) |
| `systemd/insight-api.service` | FastAPI (uvicorn, 127.0.0.1:8000) |
| `systemd/insight-worker.service` | 작업 큐 Worker + 평일 18:00 주식 수집 스케줄러 |
| `nginx/insight-pipeline.conf` | 정적 프론트 서빙, `/api` 프록시, SSE 버퍼링 해제 |
| `insight.env.example` | 서비스 공통 환경변수 (비밀값 없음). `ADMIN_CHANNEL_IDS`는 전환 전에 직접 설정(팩트시트 수정용), `ALLOWED_CHANNEL_IDS`는 선택(비면 모두 허용) |

경로 가정: 저장소 `/home/ubuntu/YoutubeSummary`, 가상환경 `venv/`, 사용자 `ubuntu` (현행 deploy.yml과 동일).

배포 자동화는 `.github/workflows/deploy.yml`(수동 실행 전용)과 `ci.yml`(검증 전용)입니다. 시스템 유닛은 서로 `Conflicts=`로 레거시(`insight-pipeline.service`)와 동시 실행되지 않습니다.
