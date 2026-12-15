"""
YouTube 클라이언트·구독 피드 (Streamlit 비의존)

- build_youtube: 자격증명 JSON → (클라이언트, 갱신된 자격증명 JSON | None)
- fetch_channel_info: 로그인 사용자 채널 정보 (레거시 get_current_user_info의 API 부분)
- fetch_feed: 구독 채널 최근 영상 — 채널별 조회를 병렬로 수행 (원본 get_recent_videos 재사용)
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from backend.services.youtube_core import SCOPES, get_recent_videos, get_subscriptions

FEED_PARALLELISM = 8


class YouTubeAuthError(Exception):
    pass


def build_youtube(creds_json: str):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_info(json.loads(creds_json), SCOPES)
    refreshed = None
    if not creds.valid and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as e:  # 토큰 폐기·만료 → 재로그인 필요
            raise YouTubeAuthError(str(e)) from e
        refreshed = creds.to_json()
    if not creds.valid:
        raise YouTubeAuthError("유효하지 않은 자격증명")
    # cache_discovery=False: 파일 캐시 경고 방지 (정적 discovery 문서 사용)
    return build('youtube', 'v3', credentials=creds, cache_discovery=False), refreshed


def fetch_channel_info(youtube) -> dict | None:
    response = youtube.channels().list(part="snippet", mine=True).execute()
    if not response.get('items'):
        return None
    channel = response['items'][0]
    return {
        'channel_id': channel['id'],
        'name': channel['snippet']['title'],
        'profile_image': channel['snippet']['thumbnails'].get('default', {}).get('url', ''),
    }


def fetch_feed(youtube_factory, days: int = 30) -> list[dict]:
    """
    youtube_factory: 스레드마다 독립 클라이언트를 만드는 함수 (googleapiclient 객체는 스레드 안전하지 않음)
    결과는 레거시와 동일하게 published_at 내림차순.
    """
    subscriptions = get_subscriptions(youtube_factory())

    def one(sub):
        return get_recent_videos(youtube_factory(), sub['channel_id'], days=days)

    all_videos: list[dict] = []
    with ThreadPoolExecutor(max_workers=FEED_PARALLELISM) as ex:
        for videos in ex.map(one, subscriptions):
            all_videos.extend(videos)
    all_videos.sort(key=lambda x: x['published_at'], reverse=True)
    return all_videos
