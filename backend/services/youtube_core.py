"""YouTube Data API 조회 (원본 보존)"""
# 자동 생성 파일: backend/tools/gen_verbatim.py
# 원본 로직 보존(ADR-002/ADR-008). 헤더 이후 정의는 app.py(main)와 바이트 동일해야 합니다.
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta

from backend.core.config import get_settings

_settings = get_settings()
DB_PATH = _settings.db_path
CONFIG_PATH = _settings.config_path
from google_auth_oauthlib.flow import Flow

CLIENT_SECRET_PATH = _settings.config_path.parent / 'client_secret.json'


# --- 이하 원본(app.py @ main) 바이트 동일 구간: 직접 수정 금지, gen_verbatim으로 재생성 ---

SCOPES = ['https://www.googleapis.com/auth/youtube.readonly']


def get_oauth_flow(redirect_uri=None):
    """OAuth Flow 객체를 생성합니다."""
    if not CLIENT_SECRET_PATH.exists():
        return None
    
    if redirect_uri is None:
        # 기본값 (하위 호환성)
        redirect_uri = 'http://localhost:8501'
        
    flow = Flow.from_client_secrets_file(
        str(CLIENT_SECRET_PATH),
        scopes=SCOPES,
        redirect_uri=redirect_uri
    )
    return flow


def get_subscriptions(youtube):
    """구독 채널 목록을 가져옵니다."""
    subscriptions = []
    next_page_token = None
    
    while True:
        request = youtube.subscriptions().list(
            part="snippet",
            mine=True,
            maxResults=50,
            pageToken=next_page_token
        )
        response = request.execute()
        
        for item in response.get('items', []):
            subscriptions.append({
                'channel_id': item['snippet']['resourceId']['channelId'],
                'channel_title': item['snippet']['title'],
                'thumbnail': item['snippet']['thumbnails'].get('default', {}).get('url', '')
            })
        
        next_page_token = response.get('nextPageToken')
        if not next_page_token:
            break
    
    return subscriptions


def get_recent_videos(youtube, channel_id: str, days: int = 3):
    """
    채널의 최근 N일 영상을 가져옵니다.
    playlistItems.list (1유닛) 사용으로 API 할당량 최적화
    쇼츠(120초 이하) 영상은 제외됩니다.
    """
    try:
        # 1. 채널의 uploads playlist ID 가져오기 (channels.list = 1유닛)
        channel_request = youtube.channels().list(
            part="contentDetails",
            id=channel_id
        )
        channel_response = channel_request.execute()
        
        if not channel_response.get('items'):
            return []
        
        uploads_playlist_id = channel_response['items'][0]['contentDetails']['relatedPlaylists']['uploads']
        
        # 2. uploads playlist에서 최근 영상 가져오기 (playlistItems.list = 1유닛)
        playlist_request = youtube.playlistItems().list(
            part="snippet",
            playlistId=uploads_playlist_id,
            maxResults=50  # 채널당 최근 50개 (쇼츠가 많을 경우 대비)
        )
        playlist_response = playlist_request.execute()
        
        # 3. N일 이내 영상만 필터링
        cutoff_date = datetime.utcnow() - timedelta(days=days)
        candidate_videos = []
        
        for item in playlist_response.get('items', []):
            published_at = item['snippet']['publishedAt']
            video_date = datetime.fromisoformat(published_at.replace('Z', '+00:00')).replace(tzinfo=None)
            
            if video_date >= cutoff_date:
                title = item['snippet']['title']
                # 제목에 #shorts 있으면 바로 제외
                if '#shorts' in title.lower() or '#short' in title.lower():
                    continue
                
                candidate_videos.append({
                    'video_id': item['snippet']['resourceId']['videoId'],
                    'title': title,
                    'channel_title': item['snippet']['channelTitle'],
                    'thumbnail': item['snippet']['thumbnails'].get('high', {}).get('url', 
                                item['snippet']['thumbnails'].get('medium', {}).get('url', '')),
                    'published_at': published_at
                })
        
        # 4. 영상 길이로 쇼츠 필터링 (videos.list = 1유닛)
        if candidate_videos:
            video_ids = [v['video_id'] for v in candidate_videos]
            videos_request = youtube.videos().list(
                part="contentDetails",
                id=','.join(video_ids)
            )
            videos_response = videos_request.execute()
            
            # 영상 길이 파싱 (PT1M30S 형식)
            duration_map = {}
            for item in videos_response.get('items', []):
                duration_str = item['contentDetails']['duration']
                # 간단한 파싱: PT로 시작, H/M/S 포함
                seconds = 0
                import re
                hours = re.search(r'(\d+)H', duration_str)
                minutes = re.search(r'(\d+)M', duration_str)
                secs = re.search(r'(\d+)S', duration_str)
                if hours:
                    seconds += int(hours.group(1)) * 3600
                if minutes:
                    seconds += int(minutes.group(1)) * 60
                if secs:
                    seconds += int(secs.group(1))
                duration_map[item['id']] = seconds
            
            # 120초 이하 영상(쇼츠) 제외
            videos = [v for v in candidate_videos if duration_map.get(v['video_id'], 0) > 120]
            return videos
        
        return []
    except Exception as e:
        return []
