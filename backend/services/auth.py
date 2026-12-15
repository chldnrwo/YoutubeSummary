"""
인증·세션 (ADR-014)

레거시 호환:
- 테이블 `oauth_states`(state, code_verifier, credentials_json), `sessions`(session_id, credentials_json) 재사용
- 레거시 쿠키 `login_session_id`(JS 쿠키 매니저가 읽고 씀)는 **읽기만** 한다 — 레거시에서 로그인한 브라우저는 새 API에서도 로그인 상태.
  새 로그인은 별도 쿠키 `ip_session`(httpOnly)에 저장한다. 같은 이름의 httpOnly 쿠키를 새로 심으면 레거시 JS가 덮어쓰거나
  지울 수 없어, 롤백 후 로그인 루프가 생기기 때문 (ADR-019)
- OAuth redirect_uri = 사이트 루트(`https://<host>`, 끝 슬래시 없음) — Google Console에 이미 등록된 값 그대로.
  프론트엔드가 `/?code&state`를 받아 `POST /api/auth/callback`으로 전달

추가(ADD-only, 마이그레이션 v6):
- sessions.user_id / last_seen_at: 요청마다 YouTube API를 호출하지 않도록 사용자 매핑 캐시
- 로그인 CSRF 방지: state를 브라우저 쿠키(`oauth_state`)와 대조 (레거시에는 없음)
- 세션 서버 측 만료: created_at + 30일 (쿠키 만료와 동일)
"""
from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from backend.core.db import get_conn, transaction
from backend.core.migrations import register

SESSION_COOKIE = "ip_session"            # 신규 스택 전용 (httpOnly)
LEGACY_SESSION_COOKIE = "login_session_id"  # 레거시 Streamlit이 JS로 관리 — 신규 스택은 읽기만 함
OAUTH_STATE_COOKIE = "oauth_state"
CSRF_COOKIE = "csrf_token"
SESSION_DAYS = 30


def _m006_sessions(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
    if "user_id" not in cols:
        conn.execute("ALTER TABLE sessions ADD COLUMN user_id INTEGER")
    if "last_seen_at" not in cols:
        conn.execute("ALTER TABLE sessions ADD COLUMN last_seen_at TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id, created_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS feed_cache (
            user_id INTEGER PRIMARY KEY,
            videos_json TEXT NOT NULL,
            fetched_at REAL NOT NULL
        )""")


register(6, "sessions user mapping + feed cache", _m006_sessions)


class AuthError(Exception):
    """로그인 실패 (사용자에게 재로그인 안내)"""


@dataclass
class SessionUser:
    session_id: str
    user_id: int
    name: str | None
    profile_image: str | None
    channel_id: str | None


# ---------------------------------------------------------------- OAuth
def _flow(redirect_uri: str):
    from backend.services.youtube_core import get_oauth_flow

    flow = get_oauth_flow(redirect_uri=redirect_uri)
    if flow is None:
        raise AuthError("client_secret.json이 없어 Google 로그인을 사용할 수 없습니다.")
    return flow


def start_login(db: Path, redirect_uri: str) -> tuple[str, str]:
    """(Google 인증 URL, state). 레거시와 동일하게 prompt=consent + PKCE, oauth_states에 저장"""
    flow = _flow(redirect_uri)
    auth_url, state = flow.authorization_url(prompt='consent')
    with transaction(db) as conn:
        conn.execute("DELETE FROM oauth_states WHERE created_at < datetime('now', '-1 hour')")
        conn.execute("INSERT INTO oauth_states (state, code_verifier) VALUES (?, ?)",
                     (state, flow.code_verifier if flow.code_verifier else 'None'))
    return auth_url, state


def finish_login(db: Path, redirect_uri: str, code: str, state: str, cookie_state: str | None,
                 channel_info_fn=None, is_allowed=None) -> str:
    """
    code 교환 → 세션 생성 → 새 session_id.
    state는 1회용(교환 시작 시 원자적으로 소유권 획득) — 레거시의 PROCESSING 스핀락을 단일 UPDATE로 대체.
    """
    if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
        raise AuthError("로그인 요청이 이 브라우저에서 시작되지 않았습니다. 다시 로그인해주세요.")
    with transaction(db) as conn:
        row = conn.execute("""UPDATE oauth_states SET credentials_json = 'PROCESSING'
                              WHERE state = ? AND credentials_json IS NULL
                                AND created_at >= datetime('now', '-1 hour')
                              RETURNING code_verifier""", (state,)).fetchone()
    if not row:
        raise AuthError("로그인 요청이 만료되었거나 이미 처리되었습니다. 다시 로그인해주세요.")
    code_verifier = None if row[0] == 'None' else row[0]
    try:
        flow = _flow(redirect_uri)
        flow.fetch_token(code=code, code_verifier=code_verifier)
        creds_json = flow.credentials.to_json()
    except Exception as e:
        raise AuthError(f"Google 토큰 교환 실패: {e}") from e
    finally:
        with transaction(db) as conn:
            conn.execute("DELETE FROM oauth_states WHERE state = ?", (state,))

    user_id = _resolve_user(db, creds_json, channel_info_fn, is_allowed)[0]
    session_id = secrets.token_urlsafe(32)
    with transaction(db) as conn:
        conn.execute("INSERT INTO sessions (session_id, credentials_json, user_id, last_seen_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                     (session_id, creds_json, user_id))
    return session_id


class NotAllowedError(AuthError):
    """허용 목록에 없는 계정 (L8)"""


def _resolve_user(db: Path, creds_json: str, channel_info_fn=None, is_allowed=None) -> tuple[int, str | None]:
    """자격증명 → (user_id, 갱신된 자격증명|None). 레거시 get_current_user_info와 동일(upsert_user 포함).
    is_allowed(channel_id)가 거짓이면 사용자 행을 만들기 전에 거부."""
    from backend.services import insights, youtube

    yt, refreshed = youtube.build_youtube(creds_json)
    info = (channel_info_fn or youtube.fetch_channel_info)(yt)
    if not info:
        raise AuthError("YouTube 채널 정보를 가져오지 못했습니다.")
    if is_allowed is not None and not is_allowed(info["channel_id"]):
        raise NotAllowedError("이 계정은 사용이 허용되지 않았습니다. 관리자에게 문의하세요.")
    return insights.upsert_user(db, info["channel_id"], info["name"], info["profile_image"]), refreshed


# ---------------------------------------------------------------- 세션
def request_session_ids(cookies) -> list[str]:
    """요청 쿠키에서 후보 세션 id (신규 쿠키 우선, 레거시 쿠키는 폴백)"""
    return [v for v in (cookies.get(SESSION_COOKIE), cookies.get(LEGACY_SESSION_COOKIE)) if v]


def user_from_cookies(db: Path, cookies, channel_info_fn=None, is_allowed=None) -> SessionUser | None:
    for sid in request_session_ids(cookies):
        user = session_user(db, sid, channel_info_fn, is_allowed)
        if user:
            return user
    return None


def session_user(db: Path, session_id: str | None, channel_info_fn=None, is_allowed=None) -> SessionUser | None:
    if not session_id:
        return None
    row = get_conn(db).execute("""
        SELECT s.session_id, s.credentials_json, s.user_id, s.created_at, u.name, u.profile_image, u.channel_id
        FROM sessions s LEFT JOIN users u ON u.id = s.user_id WHERE s.session_id = ?""", (session_id,)).fetchone()
    if not row:
        return None
    created = _parse_ts(row["created_at"])
    if created and created < datetime.utcnow() - timedelta(days=SESSION_DAYS):
        logout(db, session_id)
        return None
    user_id = row["user_id"]
    if user_id is None:
        # 레거시에서 만든 세션: 최초 1회만 YouTube로 사용자 확인 후 매핑 저장
        try:
            user_id, refreshed = _resolve_user(db, row["credentials_json"], channel_info_fn, is_allowed)
        except Exception:
            return None
        with transaction(db) as conn:
            conn.execute("UPDATE sessions SET user_id = ?, credentials_json = COALESCE(?, credentials_json) WHERE session_id = ?",
                         (user_id, refreshed, session_id))
        return session_user(db, session_id, channel_info_fn, is_allowed)
    return SessionUser(row["session_id"], user_id, row["name"], row["profile_image"], row["channel_id"])


def touch(db: Path, session_id: str) -> None:
    with transaction(db) as conn:
        conn.execute("UPDATE sessions SET last_seen_at = CURRENT_TIMESTAMP WHERE session_id = ?", (session_id,))


def logout(db: Path, session_id: str) -> None:
    with transaction(db) as conn:
        conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))


def create_dev_session(db: Path, user_id: int) -> str:
    """개발·E2E 전용 (APP_ENV≠production + DEV_LOGIN=1에서만 라우터가 노출). 가짜 자격증명."""
    session_id = "dev-" + secrets.token_urlsafe(24)
    with transaction(db) as conn:
        conn.execute("INSERT INTO sessions (session_id, credentials_json, user_id, last_seen_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                     (session_id, '{"dev": true}', user_id))
    return session_id


# ---------------------------------------------------------------- Worker용 자격증명
def credentials_for_user(db: Path, user_id: int) -> tuple[str, str] | None:
    """사용자의 가장 최근 세션 (session_id, credentials_json) — Worker의 YouTube 호출용"""
    row = get_conn(db).execute("""SELECT session_id, credentials_json FROM sessions
                                  WHERE user_id = ? AND credentials_json NOT LIKE '{"dev"%'
                                  ORDER BY COALESCE(last_seen_at, created_at) DESC LIMIT 1""", (user_id,)).fetchone()
    return (row[0], row[1]) if row else None


def youtube_for_user(db: Path, user_id: int):
    """YouTube 클라이언트 팩토리 반환. 토큰이 갱신되면 세션에 저장."""
    from backend.services import youtube

    found = credentials_for_user(db, user_id)
    if not found:
        raise youtube.YouTubeAuthError("로그인 세션이 없습니다. 다시 로그인해주세요.")
    session_id, creds_json = found
    _, refreshed = youtube.build_youtube(creds_json)
    if refreshed:
        with transaction(db) as conn:
            conn.execute("UPDATE sessions SET credentials_json = ? WHERE session_id = ?", (refreshed, session_id))
        creds_json = refreshed
    return lambda: youtube.build_youtube(creds_json)[0]


def _parse_ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
