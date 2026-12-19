"""
인스타그램 릴스 수집 (yt-dlp) — URL 정규화, 메타데이터 사전 조회, 다운로드, 호출 간 쿨다운

비용·차단 방지 원칙:
- 다운로드 전에 반드시 probe()로 길이를 확인한다 (길이 판정은 호출부 pipeline.handle_analyze_reel).
- 캡션은 extract_info 결과의 description을 그대로 쓴다 (.description 파일을 쓰지 않음).
- yt-dlp 호출(probe/download) 사이에 5~10초 랜덤 쿨다운을 둔다 (연속 제출 시 쿠키 차단 방지).
  INSTAGRAM_COOLDOWN_S="min-max"(초)로 조정, "0"이면 끔 (mock·테스트).
- 인증은 INSTAGRAM_COOKIES_PATH(Netscape cookies.txt) 우선, 없으면 INSTAGRAM_COOKIES_BROWSER(로컬 개발용).
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

log = logging.getLogger("instagram")

ID_PREFIX = "ig:"
MAX_FILESIZE = 100 * 1024 * 1024
SOCKET_TIMEOUT = 30

_PATH_RE = re.compile(r"^/(?:[A-Za-z0-9._]+/)?(?:reels?|p|tv)/([A-Za-z0-9_-]{5,})", re.I)
_HOST_RE = re.compile(r"(^|\.)instagram\.com$", re.I)

AUTH_MESSAGE = "인스타 쿠키 만료/로그인 필요"


class InstagramAuthError(PermissionError):
    """쿠키 만료·로그인 필요·차단. PermissionError라 is_transient가 재시도하지 않는다."""


def is_instagram_host(url: str) -> bool:
    try:
        host = (urlparse(url.strip()).hostname or "")
    except ValueError:
        return False
    return bool(_HOST_RE.search(host))


def parse_instagram_url(url: str) -> str | None:
    """reel/reels/p URL → shortcode (쿼리·프래그먼트 제거). 인스타 URL이 아니면 None."""
    url = (url or "").strip()
    if not url:
        return None
    if "://" not in url:
        url = "https://" + url
    try:
        u = urlparse(url)
    except ValueError:
        return None
    if not _HOST_RE.search(u.hostname or ""):
        return None
    if u.path.startswith("/share/"):  # 공유 링크 ID는 shortcode가 아님 → resolve_share_url로 먼저 풀어야 함
        return None
    m = _PATH_RE.match(u.path)
    return m.group(1) if m else None


def is_share_url(url: str) -> bool:
    try:
        u = urlparse(url.strip() if "://" in url else "https://" + url.strip())
    except ValueError:
        return False
    return bool(_HOST_RE.search(u.hostname or "")) and u.path.startswith("/share/")


def canonical_url(code: str) -> str:
    return f"https://www.instagram.com/reel/{code}/"


def video_id_of(code: str) -> str:
    return f"{ID_PREFIX}{code}"


def is_reel_video_id(video_id: str | None) -> bool:
    return bool(video_id) and video_id.startswith(ID_PREFIX)


def resolve_share_url(url: str, max_hops: int = 4, timeout: float = 5.0) -> str | None:
    """모바일 공유 링크(instagram.com/share/...)를 리다이렉트로 풀어 실제 URL을 반환. 실패하면 None.
    각 홉의 호스트가 instagram.com 계열일 때만 따라간다 (임의 호스트로의 요청 방지)."""
    import requests

    cur = url.strip() if "://" in url else "https://" + url.strip()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
    try:
        for _ in range(max_hops):
            if not is_instagram_host(cur):
                return None
            if parse_instagram_url(cur):
                return cur
            r = requests.get(cur, allow_redirects=False, timeout=timeout, stream=True, headers=headers)
            try:
                loc = r.headers.get("Location")
                status = r.status_code
            finally:
                r.close()
            if status in (301, 302, 303, 307, 308) and loc:
                nxt = urljoin(cur, loc)
                # 로그인 페이지로 보내는 경우 next 파라미터에 원래 목적지가 들어 있음
                nxt_param = parse_qs(urlparse(nxt).query).get("next")
                if nxt_param and parse_instagram_url(urljoin("https://www.instagram.com", unquote(nxt_param[0]))):
                    return urljoin("https://www.instagram.com", unquote(nxt_param[0]))
                cur = nxt
                continue
            return cur if parse_instagram_url(cur) else None
    except Exception as e:  # 네트워크 오류 등 — 호출부가 422로 안내
        log.warning("공유 링크 해석 실패: %s", e)
    return None


# ---------------------------------------------------------------- 쿨다운
_cool_lock = threading.Lock()
_last_call = 0.0


def _cooldown_range() -> tuple[float, float]:
    raw = os.environ.get("INSTAGRAM_COOLDOWN_S", "5-10").strip()
    try:
        lo, _, hi = raw.partition("-")
        a = float(lo)
        b = float(hi) if hi else a
        return (min(a, b), max(a, b))
    except ValueError:
        return (5.0, 10.0)


def _cooldown() -> None:
    """직전 yt-dlp 호출로부터 최소 간격을 보장 (프로세스 내 직렬화 — 병렬 슬롯이 겹쳐도 순서대로)."""
    global _last_call
    with _cool_lock:
        lo, hi = _cooldown_range()
        gap = random.uniform(lo, hi) if hi > 0 else 0.0
        wait = _last_call + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()


# ---------------------------------------------------------------- yt-dlp
def ydl_base_opts() -> dict:
    opts: dict = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": SOCKET_TIMEOUT,
                  "retries": 1}
    cookies = os.environ.get("INSTAGRAM_COOKIES_PATH", "").strip()
    browser = os.environ.get("INSTAGRAM_COOKIES_BROWSER", "").strip()
    if cookies:
        if not Path(cookies).is_file():
            raise InstagramAuthError(f"{AUTH_MESSAGE}: INSTAGRAM_COOKIES_PATH 파일을 찾을 수 없습니다 ({cookies})")
        opts["cookiefile"] = cookies
    elif browser:
        opts["cookiesfrombrowser"] = (browser,)
    # 쿠키·브라우저가 모두 비어 있으면 비로그인 모드로 시도한다(오류 아님).
    proxy = _proxy_url(logged_in=bool(cookies or browser))
    if proxy:
        opts["proxy"] = proxy
    return opts


def _proxy_url(logged_in: bool) -> str:
    """INSTAGRAM_PROXY_URL이 있으면 그것을 쓴다. 없으면 비로그인일 때만 config.json의 Webshare(회전) 프록시를 쓴다.

    로그인 쿠키와 회전 프록시를 함께 쓰면 요청마다 IP가 바뀌어 계정 체크포인트가 걸릴 수 있으므로,
    쿠키를 쓰는 경우 Webshare 자동 fallback은 하지 않는다(명시한 INSTAGRAM_PROXY_URL만 적용).
    """
    explicit = os.environ.get("INSTAGRAM_PROXY_URL", "").strip()
    if explicit:
        return explicit
    if logged_in:
        return ""
    try:
        from backend.services.transcript_core import CONFIG_PATH
        if Path(CONFIG_PATH).exists():
            cfg = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8")).get("WEBSHARE_PROXY", {})
            if cfg.get("enabled") and cfg.get("username") and cfg.get("password"):
                return f"http://{cfg['username']}:{cfg['password']}@p.webshare.io:80"
    except Exception as e:  # 프록시 설정 실패는 직접 연결로 대체
        log.warning("Webshare 프록시 설정 로드 실패, 직접 연결 사용: %s", type(e).__name__)
    return ""


_AUTH_HINT = re.compile(
    r"login|log in|cookie|rate.?limit|too many|401|403|checkpoint|challenge|private|restricted|"
    r"not available|empty media response|requested content is not available", re.I)


def _map_error(e: Exception) -> Exception:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
    if isinstance(e, InstagramAuthError):
        return e
    if _AUTH_HINT.search(msg):
        return InstagramAuthError(f"{AUTH_MESSAGE} (또는 비공개/삭제/차단): {msg[:300]}")
    return e


def _ydl(opts: dict):
    import yt_dlp

    return yt_dlp.YoutubeDL(opts)


def probe(url: str) -> dict:
    """다운로드 없이 메타데이터만 조회. {duration, uploader, timestamp, description, title}"""
    _cooldown()
    try:
        with _ydl({**ydl_base_opts(), "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        raise _map_error(e) from e
    if not isinstance(info, dict):
        raise ValueError("인스타 게시물 정보를 가져오지 못했습니다.")
    if info.get("_type") == "playlist":  # 캐러셀 등
        entries = [x for x in (info.get("entries") or []) if x]
        if not entries:
            raise ValueError("영상이 없는 게시물입니다.")
        info = {**entries[0], "description": info.get("description") or entries[0].get("description")}
    if not info.get("duration") and not info.get("formats") and not info.get("url"):
        raise ValueError("영상이 아닌 게시물입니다.")
    return {"duration": info.get("duration"), "uploader": info.get("uploader") or info.get("channel"),
            "timestamp": info.get("timestamp"), "description": info.get("description") or "",
            "title": info.get("title") or ""}


def _format_selector() -> str:
    """음성 없는 video-only로 떨어지지 않게 acodec!=none을 우선한다."""
    if shutil.which("ffmpeg"):
        return "best[ext=mp4][acodec!=none]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[acodec!=none]/best"
    return "best[ext=mp4][acodec!=none]/best[acodec!=none]/best"


def download(url: str, tmpdir: str | Path) -> dict:
    """영상만 임시 디렉터리에 저장. {path, has_audio, duration}. 인스타는 probe에 길이가 없는 경우가 있어 다운로드 결과로 보완한다. 캡션은 probe 결과를 사용한다."""
    _cooldown()
    opts = {**ydl_base_opts(), "format": _format_selector(), "outtmpl": str(Path(tmpdir) / "reel.%(ext)s"),
            "merge_output_format": "mp4", "max_filesize": MAX_FILESIZE}
    try:
        with _ydl(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as e:
        raise _map_error(e) from e
    files = sorted(Path(tmpdir).glob("reel.*"))
    files = [f for f in files if f.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv")]
    if not files:
        raise ValueError("영상 파일을 받지 못했습니다 (용량 초과 또는 형식 오류).")
    acodec = None
    if isinstance(info, dict):
        req = (info.get("requested_downloads") or [{}])[0]
        acodec = req.get("acodec") or info.get("acodec")
        if acodec is None and req.get("requested_formats"):
            acodec = next((f.get("acodec") for f in req["requested_formats"] if f.get("acodec") not in (None, "none")), None)
    has_audio = None if acodec is None else acodec != "none"
    duration = info.get("duration") if isinstance(info, dict) else None
    if duration is None and isinstance(info, dict):
        duration = (info.get("requested_downloads") or [{}])[0].get("duration")
    if has_audio is False:
        log.warning("오디오 없는 영상만 받았습니다 (ffmpeg 없음 또는 무음 릴스): %s", url)
    return {"path": str(files[0]), "has_audio": has_audio, "duration": duration}
