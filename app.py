"""
Insight Pipeline - YouTube 영상 심층 분석 애플리케이션
YouTube 영상의 자막을 추출하고 Google Gemini AI를 활용하여 지식을 추출합니다.
"""

import re
import json
import sys

def _dbg(msg):
    sys.stderr.write(f"{msg}\n")
    sys.stderr.flush()
import sqlite3
import os
import threading
import requests
from concurrent.futures import ThreadPoolExecutor, Future
from datetime import datetime, timedelta
from pathlib import Path
import uuid
import pandas as pd
from io import StringIO
import streamlit as st
import streamlit.components.v1 as components
import extra_streamlit_components as stx
import google.generativeai as genai
import chromadb
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api.proxies import WebshareProxyConfig

# Wiki 모듈
from wiki import init_wiki_tables, extract_wiki_data, render_wiki_tab

# Retrieval 및 RAG 모듈
from retrieval import init_retrieval_tables
from search_quality_log import init_log_table
from rag_agent import RAGAgent

# YouTube API imports
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

# ============================================================
# 페이지 설정 (가장 먼저 호출되어야 함)
# ============================================================
st.set_page_config(
    page_title="Insight Pipeline",
    page_icon="🔍",
    layout="wide",
    initial_sidebar_state="expanded"
)
# 쿠키 매니저 초기화 (최신 Streamlit에서는 캐시 내에 위젯 생성을 경고하므로 key를 고정하여 직접 호출)
cookie_manager = stx.CookieManager(key="global_cookie_manager")

# ============================================================
# 커스텀 CSS
# ============================================================
st.markdown("""
<style>
    /* 사이드바 버튼 텍스트 ellipsis */
    section[data-testid="stSidebar"] button p {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }
    /* 제목 버튼 (st-key-view_) - 왼쪽 정렬 */
    [class*="st-key-view_"] button {
        justify-content: flex-start !important;
    }
    [class*="st-key-view_"] button div {
        justify-content: flex-start !important;
    }
    /* 삭제 버튼 (st-key-del_) - 가운데 정렬 */
    [class*="st-key-del_"] button {
        justify-content: center !important;
    }
    /* 영상 카드 그리드 - 제목 2줄 제한 */
    .video-title {
        display: -webkit-box;
        -webkit-line-clamp: 2;
        -webkit-box-orient: vertical;
        overflow: hidden;
        text-overflow: ellipsis;
        min-height: 2.8em;
        line-height: 1.4em;
        font-weight: 600;
        font-size: 14px;
    }
    .video-channel {
        font-size: 12px;
        color: #666;
        margin-top: 4px;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    /* 썸네일 이미지 비율 고정 (스크롤 튐 방지) */
    [data-testid="stImage"] img {
        aspect-ratio: 16 / 9;
        object-fit: cover;
    }
</style>
""", unsafe_allow_html=True)

# ============================================================
# 경로 설정
# ============================================================
BASE_PATH = Path(__file__).parent
DB_PATH = BASE_PATH / "insights.db"
CLIENT_SECRET_PATH = BASE_PATH / "client_secret.json"
TOKEN_PATH = BASE_PATH / "token.json"
CONFIG_PATH = BASE_PATH / "config.json"

# OAuth 스코프
SCOPES = ['https://www.googleapis.com/auth/youtube.readonly']

# ============================================================
# 병렬 분석 관리 (글로벌)
# ============================================================
_analysis_executor = ThreadPoolExecutor(max_workers=3)
_analysis_status = {}  # {video_id: 'queued'|'running'|'done'|'error'}
_analysis_lock = threading.Lock()

# 주식 스케줄러 (글로벌)
_stock_scheduler = None
_stock_fetch_status = {}  # {symbol: {'status': str, 'message': str, 'updated_at': str}}
_stock_fetch_lock = threading.Lock()


# ============================================================
# 데이터베이스 함수
# ============================================================
def init_database():
    """데이터베이스와 테이블을 초기화합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # 사용자 테이블
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id TEXT NOT NULL UNIQUE,
            name TEXT,
            profile_image TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            video_url TEXT NOT NULL,
            title TEXT,
            transcript TEXT,
            analysis_result TEXT NOT NULL,
            user_id INTEGER REFERENCES users(id),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    try:
        cursor.execute("ALTER TABLE insights ADD COLUMN title TEXT")
    except sqlite3.OperationalError:
        pass
    
    try:
        cursor.execute("ALTER TABLE insights ADD COLUMN user_id INTEGER REFERENCES users(id)")
    except sqlite3.OperationalError:
        pass
        
    try:
        cursor.execute("ALTER TABLE insights ADD COLUMN published_at TIMESTAMP")
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE insights ADD COLUMN category TEXT DEFAULT '그 외'")
    except sqlite3.OperationalError:
        pass

    try:
        cursor.execute("ALTER TABLE insights ADD COLUMN channel_title TEXT")
    except sqlite3.OperationalError:
        pass
        
    try:
        cursor.execute("ALTER TABLE insights ADD COLUMN model_name TEXT")
    except sqlite3.OperationalError:
        pass
    
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_video_id ON insights(video_id)
    """)
    
    # 주식 종목 마스터 테이블
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS stocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            name TEXT NOT NULL,
            market TEXT DEFAULT 'KRX',
            user_id INTEGER REFERENCES users(id),
            stock_type TEXT DEFAULT 'DAILY',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    try:
        cursor.execute("ALTER TABLE stocks ADD COLUMN user_id INTEGER REFERENCES users(id)")
    except sqlite3.OperationalError:
        pass
        
    try:
        cursor.execute("ALTER TABLE stocks ADD COLUMN stock_type TEXT DEFAULT 'DAILY'")
    except sqlite3.OperationalError:
        pass
    
    # 기존 인덱스는 남겨두거나 에러 무시, 새로운 인덱스 생성: (symbol, user_id, stock_type)
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_stock_user_symbol_type ON stocks(symbol, user_id, stock_type)
    """)
    
    # 일별 시세 테이블
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            open_price REAL,
            high_price REAL,
            low_price REAL,
            close_price REAL,
            volume INTEGER,
            market_cap INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (stock_id) REFERENCES stocks(id),
            UNIQUE(stock_id, date)
        )
    """)
    
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_stock_date ON daily_prices(stock_id, date)
    """)
    
    # OAuth 상태 저장 테이블 (세션 유실 방지용)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS oauth_states (
            state TEXT PRIMARY KEY,
            code_verifier TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    try:
        cursor.execute("ALTER TABLE oauth_states ADD COLUMN credentials_json TEXT")
    except sqlite3.OperationalError:
        pass
        
    # 영구 로그인용 세션 테이블
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            credentials_json TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # 분석 읽음(확인) 상태 테이블
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS read_insights (
            user_id INTEGER NOT NULL,
            insight_id INTEGER NOT NULL,
            read_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, insight_id),
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (insight_id) REFERENCES insights(id) ON DELETE CASCADE
        )
    """)

    # RAG 챗봇 대화 기록 테이블
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rag_chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            query TEXT NOT NULL,
            response TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)
    
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_rag_chat_user ON rag_chat_history(user_id)
    """)
    
    # 컨센서스 데이터 테이블
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS consensus_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id INTEGER NOT NULL,
            year TEXT NOT NULL,
            item_name TEXT NOT NULL,
            value REAL,
            is_estimate INTEGER DEFAULT 1,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (stock_id) REFERENCES stocks(id),
            UNIQUE(stock_id, year, item_name)
        )
    """)
    
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_consensus_stock ON consensus_data(stock_id)
    """)
    
    conn.commit()
    conn.close()


def upsert_user(channel_id: str, name: str = None, profile_image: str = None) -> int:
    """사용자를 등록하거나 기존 사용자 ID를 반환합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("SELECT id FROM users WHERE channel_id = ?", (channel_id,))
    row = cursor.fetchone()
    
    if row:
        user_id = row[0]
        # 이름/프로필 이미지 업데이트
        if name or profile_image:
            cursor.execute(
                "UPDATE users SET name = COALESCE(?, name), profile_image = COALESCE(?, profile_image) WHERE id = ?",
                (name, profile_image, user_id)
            )
            conn.commit()
    else:
        cursor.execute(
            "INSERT INTO users (channel_id, name, profile_image) VALUES (?, ?, ?)",
            (channel_id, name, profile_image)
        )
        conn.commit()
        user_id = cursor.lastrowid
        
        # 최초 사용자: 기존 user_id=NULL 데이터 마이그레이션
        cursor.execute("UPDATE insights SET user_id = ? WHERE user_id IS NULL", (user_id,))
        cursor.execute("UPDATE stocks SET user_id = ? WHERE user_id IS NULL", (user_id,))
        cursor.execute("UPDATE hidden_videos SET user_id = ? WHERE user_id IS NULL", (user_id,))
        conn.commit()
        print(f"[USER] 신규 등록 + 기존 데이터 마이그레이션: {name} ({channel_id})")
    
    conn.close()
    return user_id


def create_rag_session(user_id: int, title: str) -> int:
    """새로운 RAG 세션을 생성하고 session_id를 반환합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO rag_sessions (user_id, title)
        VALUES (?, ?)
    """, (user_id, title))
    session_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return session_id

def get_rag_sessions(user_id: int) -> list:
    """사용자의 모든 RAG 세션 목록을 반환합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT id, title, created_at
            FROM rag_sessions
            WHERE user_id = ?
            ORDER BY id DESC
        """, (user_id,))
        rows = cursor.fetchall()
        conn.close()
        return [{'id': r[0], 'title': r[1], 'created_at': r[2]} for r in rows]
    except Exception:
        conn.close()
        return []

def delete_rag_session(session_id: int):
    """특정 RAG 세션과 관련 대화 기록을 삭제합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM rag_chat_history WHERE session_id = ?", (session_id,))
    cursor.execute("DELETE FROM rag_sessions WHERE id = ?", (session_id,))
    conn.commit()
    conn.close()

def save_rag_chat(user_id: int, query: str, response: str, session_id: int = None):
    """RAG 챗봇 대화 기록을 DB에 저장합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    if session_id:
        cursor.execute("""
            INSERT INTO rag_chat_history (user_id, query, response, session_id)
            VALUES (?, ?, ?, ?)
        """, (user_id, query, response, session_id))
    else:
        cursor.execute("""
            INSERT INTO rag_chat_history (user_id, query, response)
            VALUES (?, ?, ?)
        """, (user_id, query, response))
    conn.commit()
    conn.close()


def get_rag_history(user_id: int, limit: int = 50, session_id: int = None) -> list:
    """RAG 챗봇 대화 기록을 최근 순(최대 limit개)으로 가져와 시간 역순(과거 -> 최근)으로 반환합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    try:
        if session_id:
            cursor.execute("""
                SELECT query, response, created_at
                FROM rag_chat_history
                WHERE user_id = ? AND session_id = ?
                ORDER BY id DESC
                LIMIT ?
            """, (user_id, session_id, limit))
        else:
            # session_id가 없으면 구버전 호환 또는 session 없는 기록 조회
            cursor.execute("""
                SELECT query, response, created_at
                FROM rag_chat_history
                WHERE user_id = ? AND session_id IS NULL
                ORDER BY id DESC
                LIMIT ?
            """, (user_id, limit))
        rows = cursor.fetchall()
        conn.close()
        
        history = []
        for row in reversed(rows):
            history.append({
                'query': row[0],
                'response': row[1],
                'created_at': row[2]
            })
        return history
    except Exception:
        conn.close()
        return []


def get_all_rag_history(user_id: int, session_id: int = None) -> list:
    """RAG 챗봇 대화 기록 전체를 역순(최신순)으로 반환합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    try:
        if session_id:
            cursor.execute("""
                SELECT query, response, created_at
                FROM rag_chat_history
                WHERE user_id = ? AND session_id = ?
                ORDER BY id DESC
            """, (user_id, session_id))
        else:
            cursor.execute("""
                SELECT query, response, created_at
                FROM rag_chat_history
                WHERE user_id = ?
                ORDER BY id DESC
            """, (user_id,))
        rows = cursor.fetchall()
        conn.close()
        
        history = []
        for row in rows:
            history.append({
                'query': row[0],
                'response': row[1],
                'created_at': row[2]
            })
        return history
    except Exception:
        conn.close()
        return []


def clear_rag_history(user_id: int, session_id: int = None):
    """RAG 챗봇 대화 기록을 초기화합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    if session_id:
        cursor.execute("""
            DELETE FROM rag_chat_history
            WHERE user_id = ? AND session_id = ?
        """, (user_id, session_id))
    else:
        cursor.execute("""
            DELETE FROM rag_chat_history
            WHERE user_id = ?
        """, (user_id,))
    conn.commit()
    conn.close()


def get_current_user_info(youtube) -> dict | None:
    """로그인된 YouTube 계정의 사용자 정보를 가져와 DB에 저장/반환합니다."""
    try:
        response = youtube.channels().list(part="snippet", mine=True).execute()
        if not response.get('items'):
            return None
        
        channel = response['items'][0]
        channel_id = channel['id']
        name = channel['snippet']['title']
        profile_image = channel['snippet']['thumbnails'].get('default', {}).get('url', '')
        
        user_id = upsert_user(channel_id, name, profile_image)
        return {
            'user_id': user_id,
            'channel_id': channel_id,
            'name': name,
            'profile_image': profile_image
        }
    except Exception as e:
        print(f"[ERROR] 사용자 정보 조회 실패: {e}")
        return None


def save_insight(video_id: str, video_url: str, title: str, transcript: str, analysis_result: str, user_id: int = None, published_at: str = None, category: str = '그 외', channel_title: str = None, model_name: str = None):
    """분석 결과를 데이터베이스에 저장합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        INSERT INTO insights (video_id, video_url, title, transcript, analysis_result, user_id, published_at, category, channel_title, model_name)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (video_id, video_url, title, transcript, analysis_result, user_id, published_at, category, channel_title, model_name))
    db_id = cursor.lastrowid
    
    conn.commit()
    conn.close()
    
    # ----------------------------------------------------
    # RAG (ChromaDB) 자동 연동
    # ----------------------------------------------------
    try:
        chroma_client = chromadb.PersistentClient(path='chroma_db')
        collection = chroma_client.get_or_create_collection(name="insights_collection")
        
        text_to_embed = f"Title: {title}\n\nAnalysis:\n{analysis_result}"
        embed_result = genai.embed_content(
            model="models/gemini-embedding-2",
            content=text_to_embed,
            task_type="retrieval_document"
        )
        embedding = embed_result['embedding']
        
        doc_id = f"insight_{db_id}_{video_id}"
        collection.add(
            ids=[doc_id],
            embeddings=[embedding],
            metadatas=[{
                "video_id": video_id,
                "title": title if title else "제목 없음",
                "video_url": video_url,
                "created_at": published_at if published_at else "",
                "user_id": user_id if user_id else -1,
                "category": category if category else "그 외"
            }],
            documents=[text_to_embed]
        )
    except Exception as e:
        print(f"[RAG ERROR] ChromaDB 저장 실패: {e}")
        
    # ----------------------------------------------------
    # RAG (FTS5) 자동 연동
    # ----------------------------------------------------
    try:
        conn2 = sqlite3.connect(DB_PATH)
        conn2.execute(
            "INSERT INTO insights_fts(rowid, title, analysis_result, transcript) VALUES (?, ?, ?, ?)",
            (db_id, title, analysis_result, transcript)
        )
        conn2.commit()
        conn2.close()
    except Exception as e:
        print(f"[RAG ERROR] FTS5 저장 실패: {e}")
    
    # 위키 엔터티·주장 자동 추출
    try:
        _api_key = None
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                _api_key = json.load(f).get('GOOGLE_API_KEY', '')
        if _api_key and user_id:
            extract_wiki_data(str(DB_PATH), db_id, _api_key, user_id)
            print(f"[WIKI] 엔터티·주장 추출 완료 (insight_id={db_id})")
    except Exception as e:
        print(f"[WIKI ERROR] 위키 추출 실패 (insight_id={db_id}): {e}")

    return db_id


def get_all_insights(user_id: int = None, include_analysis: bool = False):
    """저장된 분석 결과를 조회합니다. user_id가 주어지면 해당 사용자 것만."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    columns = "id, video_id, video_url, title, analysis_result, created_at, published_at, category, channel_title" if include_analysis else "id, video_id, video_url, title, created_at, published_at, category, channel_title"
    
    if user_id is not None:
        cursor.execute(f"""
            SELECT {columns}
            FROM insights
            WHERE user_id = ?
            ORDER BY created_at DESC
        """, (user_id,))
    else:
        cursor.execute(f"""
            SELECT {columns}
            FROM insights
            ORDER BY created_at DESC
        """)
    
    results = cursor.fetchall()
    conn.close()
    return results


def save_newspaper(user_id: int, title: str, target_period: str, content: str):
    """생성된 신문을 데이터베이스에 저장합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        INSERT INTO newspapers (user_id, title, target_period, content)
        VALUES (?, ?, ?, ?)
    """, (user_id, title, target_period, content))
    
    conn.commit()
    conn.close()


def get_all_newspapers(user_id: int):
    """저장된 신문 목록을 조회합니다."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT * FROM newspapers
        WHERE user_id = ?
        ORDER BY created_at DESC
    """, (user_id,))
    
    results = cursor.fetchall()
    conn.close()
    return results


def get_insight_by_id(insight_id: int):
    """특정 ID의 분석 결과를 조회합니다."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT * FROM insights WHERE id = ?
    """, (insight_id,))
    
    result = cursor.fetchone()
    conn.close()
    return result


def delete_insight(insight_id: int):
    """특정 분석 결과를 삭제합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("DELETE FROM read_insights WHERE insight_id = ?", (insight_id,))
    cursor.execute("DELETE FROM insights WHERE id = ?", (insight_id,))
    
    conn.commit()
    conn.close()


def mark_insight_as_read(user_id: int, insight_id: int):
    """특정 분석 결과를 읽음 상태로 표시합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT OR IGNORE INTO read_insights (user_id, insight_id)
        VALUES (?, ?)
    """, (user_id, insight_id))
    conn.commit()
    conn.close()


def get_read_insight_ids(user_id: int) -> set:
    """사용자가 읽은 분석 결과 ID 집합을 가져옵니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT insight_id FROM read_insights WHERE user_id = ?", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return {row[0] for row in rows}


def hide_video(video_id: str, user_id: int = None):
    """영상을 숨김 처리합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO hidden_videos (video_id, user_id) VALUES (?, ?)", (video_id, user_id))
    conn.commit()
    conn.close()


def unhide_video(video_id: str, user_id: int = None):
    """영상 숨김을 해제합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    if user_id is not None:
        cursor.execute("DELETE FROM hidden_videos WHERE video_id = ? AND user_id = ?", (video_id, user_id))
    else:
        cursor.execute("DELETE FROM hidden_videos WHERE video_id = ?", (video_id,))
    conn.commit()
    conn.close()


def get_hidden_video_ids(user_id: int = None) -> set:
    """숨긴 영상 ID 목록을 반환합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    if user_id is not None:
        cursor.execute("SELECT video_id FROM hidden_videos WHERE user_id = ?", (user_id,))
    else:
        cursor.execute("SELECT video_id FROM hidden_videos")
    result = {row[0] for row in cursor.fetchall()}
    conn.close()
    return result


# ============================================================
# 주식 데이터 DB 함수
# ============================================================
def get_or_create_stock(symbol: str, name: str, user_id: int = None, stock_type: str = 'DAILY', group_id: int = None) -> int:
    """종목 코드로 stocks 테이블 조회/생성 후 ID 반환."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    if user_id is not None:
        cursor.execute("SELECT id, group_id FROM stocks WHERE symbol = ? AND user_id = ? AND stock_type = ?", (symbol, user_id, stock_type))
    else:
        cursor.execute("SELECT id, group_id FROM stocks WHERE symbol = ? AND user_id IS NULL AND stock_type = ?", (symbol, stock_type))
    row = cursor.fetchone()
    
    if row:
        stock_id = row[0]
        # 이미 등록된 종목이라도, 사용자가 선택한 그룹으로 업데이트하여 폴더 이동을 지원합니다.
        if row[1] != group_id:
            cursor.execute("UPDATE stocks SET group_id = ? WHERE id = ?", (group_id, stock_id))
            conn.commit()
    else:
        cursor.execute(
            "INSERT INTO stocks (symbol, name, user_id, stock_type, group_id) VALUES (?, ?, ?, ?, ?)",
            (symbol, name, user_id, stock_type, group_id)
        )
        conn.commit()
        stock_id = cursor.lastrowid
    
    conn.close()
    return stock_id


def save_daily_prices_bulk(stock_id: int, records: list):
    """일별 시세 데이터를 벌크로 저장합니다. 중복은 무시합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.executemany("""
        INSERT OR IGNORE INTO daily_prices
        (stock_id, date, open_price, high_price, low_price, close_price, volume, market_cap)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, [(stock_id, r['date'], r['open'], r['high'], r['low'], r['close'], r['volume'], r.get('market_cap')) for r in records])
    
    conn.commit()
    inserted = cursor.rowcount
    conn.close()
    return inserted


def get_watched_stocks(user_id: int = None, stock_type: str = 'DAILY'):
    """등록된 관심 종목 목록을 그룹 정보와 함께 조회합니다."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    if user_id is not None:
        cursor.execute("""
            SELECT s.id, s.symbol, s.name, s.market, s.created_at, s.group_id,
                   g.name as group_name,
                   MAX(dp.date) as last_date,
                   COUNT(dp.id) as data_count
            FROM stocks s
            LEFT JOIN stock_groups g ON s.group_id = g.id
            LEFT JOIN daily_prices dp ON s.id = dp.stock_id
            WHERE s.user_id = ? AND s.stock_type = ?
            GROUP BY s.id
            ORDER BY g.name ASC, s.created_at DESC
        """, (user_id, stock_type))
    else:
        cursor.execute("""
            SELECT s.id, s.symbol, s.name, s.market, s.created_at, s.group_id,
                   g.name as group_name,
                   MAX(dp.date) as last_date,
                   COUNT(dp.id) as data_count
            FROM stocks s
            LEFT JOIN stock_groups g ON s.group_id = g.id
            LEFT JOIN daily_prices dp ON s.id = dp.stock_id
            WHERE s.stock_type = ?
            GROUP BY s.id
            ORDER BY g.name ASC, s.created_at DESC
        """, (stock_type,))
    
    results = cursor.fetchall()
    conn.close()
    return results


def get_groups(user_id: int, group_type: str):
    """사용자의 관심 종목 그룹 목록을 조회합니다."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, name FROM stock_groups WHERE user_id = ? AND group_type = ? ORDER BY created_at ASC",
        (user_id, group_type)
    )
    results = cursor.fetchall()
    conn.close()
    return results

def create_group(user_id: int, name: str, group_type: str):
    """새로운 관심 종목 그룹을 생성합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO stock_groups (user_id, name, group_type) VALUES (?, ?, ?)",
        (user_id, name, group_type)
    )
    conn.commit()
    group_id = cursor.lastrowid
    conn.close()
    return group_id

def delete_group(group_id: int):
    """그룹을 삭제하고, 해당 그룹에 속한 종목들을 미지정 상태로 변경합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("UPDATE stocks SET group_id = NULL WHERE group_id = ?", (group_id,))
    cursor.execute("DELETE FROM stock_groups WHERE id = ?", (group_id,))
    conn.commit()
    conn.close()


def get_daily_prices(stock_id: int, limit: int = 60):
    """종목의 일별 시세를 최신순으로 조회합니다."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT date, open_price, high_price, low_price, close_price, volume, market_cap
        FROM daily_prices
        WHERE stock_id = ?
        ORDER BY date DESC
        LIMIT ?
    """, (stock_id, limit))
    
    results = cursor.fetchall()
    conn.close()
    return results



def render_group_management(user_id: int, stock_type: str, prefix: str):
    import streamlit as st
    groups = get_groups(user_id, stock_type)
    
    with st.expander("📂 그룹 관리 (추가/삭제)"):
        col1, col2 = st.columns([3, 1])
        with col1:
            new_group_name = st.text_input("새 그룹 이름", key=f"new_group_{prefix}", label_visibility="collapsed", placeholder="새 그룹 이름")
        with col2:
            if st.button("추가", key=f"add_group_{prefix}", use_container_width=True):
                if new_group_name:
                    create_group(user_id, new_group_name, stock_type)
                    st.success("그룹 생성 완료")
                    st.rerun()
                    
        if groups:
            st.markdown("---")
            for g in groups:
                col_n, col_d = st.columns([4, 1])
                col_n.markdown(f"**{g['name']}**")
                if col_d.button("삭제", key=f"del_group_{prefix}_{g['id']}", use_container_width=True):
                    delete_group(g['id'])
                    st.warning("그룹 삭제 완료")
                    st.rerun()
    return groups

def render_watched_stocks_grouped(watched_list, render_item_func, prefix):
    import streamlit as st
    if not watched_list:
        st.info("📭 관심 종목을 등록해주세요.")
        return
        
    # 그룹별 분류
    from collections import defaultdict
    grouped = defaultdict(list)
    for s in watched_list:
        gname = s['group_name'] if s['group_name'] else "미지정"
        grouped[gname].append(s)
        
    for gname, stocks in grouped.items():
        with st.expander(f"📁 {gname} ({len(stocks)}종목)", expanded=True):
            for stock in stocks:
                render_item_func(stock)
                st.markdown("---")

def delete_stock(stock_id: int):
    """종목과 관련 시세 데이터를 삭제합니다."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("DELETE FROM consensus_data WHERE stock_id = ?", (stock_id,))
    cursor.execute("DELETE FROM daily_prices WHERE stock_id = ?", (stock_id,))
    cursor.execute("DELETE FROM stocks WHERE id = ?", (stock_id,))
    
    conn.commit()
    conn.close()


# ============================================================
# 컨센서스 데이터 수집/저장/조회 함수
# ============================================================
def fetch_consensus_data(symbol: str) -> dict | None:
    """
    네이버 금융(WiseReport)에서 컨센서스 영업이익(발표기준) 데이터를 수집합니다.
    Returns: {'name': 종목명, 'records': [{'year': '2026', 'value': 123456, 'is_estimate': 1}, ...]}
    """
    import urllib3
    urllib3.disable_warnings()
    
    _headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36',
    }
    
    base = 'https://navercomp.wisereport.co.kr/v2/company'
    
    try:
        session = requests.Session()
        session.verify = False
        session.headers.update(_headers)
        
        # 프록시 설정 (웹쉐어)
        try:
            if CONFIG_PATH.exists():
                with open(CONFIG_PATH, 'r') as f:
                    config = json.load(f)
                proxy_cfg = config.get('WEBSHARE_PROXY', {})
                if proxy_cfg.get('enabled') and proxy_cfg.get('username') and proxy_cfg.get('password'):
                    proxy_url = f"http://{proxy_cfg['username']}:{proxy_cfg['password']}@p.webshare.io:80"
                    session.proxies.update({
                        'http': proxy_url,
                        'https': proxy_url
                    })
        except Exception as e:
            print(f"[CONSENSUS] 프록시 설정 로드 실패: {e}")
            
        # 1. 메인 페이지에서 encparam, id 추출
        page_url = f"{base}/c1010001.aspx?cmp_cd={symbol}"
        resp = session.get(page_url, timeout=15)
        text = resp.text
        
        enc_match = re.search(r"encparam\s*:\s*'([^']+)'", text)
        id_match = re.search(r"id\s*:\s*'([^']+)'\s*\?", text)
        
        encparam = enc_match.group(1) if enc_match else ''
        id_val = id_match.group(1) if id_match else ''
        
        if not encparam:
            print(f"[CONSENSUS] encparam 추출 실패: {symbol}")
            return None
        
        # 2. AJAX 호출 - 연간 재무 데이터
        ajax_url = f"{base}/ajax/cF1001.aspx"
        params = {
            'cmp_cd': symbol,
            'fin_typ': '0',
            'freq_typ': 'Y',
            'extY': '3',
            'extQ': '0',
            'encparam': encparam,
            'id': id_val,
        }
        
        ajax_resp = session.get(ajax_url, params=params, headers={
            'Referer': page_url,
            'X-Requested-With': 'XMLHttpRequest',
        }, timeout=15)
        
        if len(ajax_resp.text.strip()) < 10:
            print(f"[CONSENSUS] AJAX 빈 응답: {symbol}")
            return None
        
        # 3. pandas로 파싱
        dfs = pd.read_html(StringIO(ajax_resp.text), encoding='utf-8')
        
        if len(dfs) < 2:
            print(f"[CONSENSUS] 테이블 부족: {symbol}")
            return None
        
        df = dfs[1]  # 두번째 테이블이 재무데이터
        
        # 종목명 추출 (title 태그에서)
        name_match = re.search(r'<title>\s*(.+?)\s*:\s*(?:Npay|네이버)', resp.text)
        stock_name = name_match.group(1).strip() if name_match else symbol
        
        # 영업이익(발표기준) 행 (인덱스 2)
        row = df.iloc[2]
        
        # 컬럼에서 연도 추출 및 데이터 매핑
        records = []
        for col_idx in range(1, len(df.columns)):
            col_name = str(df.columns[col_idx])
            # 연도 추출 (예: "2026/12(E)" 또는 "('매출액', '2026/12(E)  (IFRS연)')")
            year_match = re.search(r'(\d{4})/\d{2}', col_name)
            if not year_match:
                continue
            
            year = year_match.group(1)
            is_estimate = 1 if '(E)' in col_name else 0
            value = row.iloc[col_idx]
            
            # NaN 체크
            if pd.isna(value):
                continue
            
            # 26~28년만 필터
            if year in ('2026', '2027', '2028'):
                records.append({
                    'year': year,
                    'value': float(value),
                    'is_estimate': is_estimate,
                })
        
        print(f"[CONSENSUS] {stock_name}({symbol}): {len(records)}건 수집")
        return {'name': stock_name, 'records': records}
    
    except Exception as e:
        print(f"[CONSENSUS ERROR] {symbol}: {e}")
        return None


def save_consensus_data(stock_id: int, records: list):
    """컨센서스 데이터를 DB에 저장합니다 (UPSERT)."""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    for r in records:
        cursor.execute("""
            INSERT INTO consensus_data (stock_id, year, item_name, value, is_estimate, updated_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(stock_id, year, item_name)
            DO UPDATE SET value = excluded.value, is_estimate = excluded.is_estimate, updated_at = CURRENT_TIMESTAMP
        """, (stock_id, r['year'], '영업이익(발표기준)', r['value'], r['is_estimate']))
    
    conn.commit()
    conn.close()
    return len(records)


def get_consensus_data(stock_id: int) -> list:
    """특정 종목의 컨센서스 데이터를 조회합니다."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT year, item_name, value, is_estimate, updated_at
        FROM consensus_data
        WHERE stock_id = ?
        ORDER BY year ASC
    """, (stock_id,))
    
    results = cursor.fetchall()
    conn.close()
    return results


def get_all_consensus_summary(user_id: int) -> list:
    """
    사용자의 전체 관심종목 컨센서스 영업이익 요약을 조회합니다.
    Returns: [{'stock_id', 'symbol', 'name', 'y2026', 'y2027', 'y2028', 'updated_at'}, ...]
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT 
            s.id as stock_id,
            s.symbol,
            s.name,
            MAX(CASE WHEN cd.year = '2026' THEN cd.value END) as y2026,
            MAX(CASE WHEN cd.year = '2027' THEN cd.value END) as y2027,
            MAX(CASE WHEN cd.year = '2028' THEN cd.value END) as y2028,
            MAX(cd.updated_at) as updated_at
        FROM stocks s
        LEFT JOIN consensus_data cd ON s.id = cd.stock_id AND cd.item_name = '영업이익(발표기준)'
        WHERE s.user_id = ?
        GROUP BY s.id
        ORDER BY s.name ASC
    """, (user_id,))
    
    results = cursor.fetchall()
    conn.close()
    return results


# ============================================================
# KRX 종목 목록 (자동완성 검색용)
# ============================================================
_krx_stock_list: list[dict] | None = None


def load_krx_stock_list() -> list[dict]:
    """KRX 상장법인 목록을 다운로드하여 캐시합니다."""
    global _krx_stock_list
    if _krx_stock_list is not None:
        return _krx_stock_list
    
    try:
        url = "http://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        resp.encoding = 'EUC-KR'  # 한글 깨짐 방지
        
        text = resp.text
        trs = re.findall(r'<tr[^>]*>(.*?)</tr>', text, re.DOTALL)
        
        stocks = []
        for tr in trs:
            tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.DOTALL)
            cells = [re.sub(r'<[^>]+>', '', td).strip() for td in tds]
            if len(cells) >= 3 and re.match(r'^[0-9A-Z]{6}$', cells[2]):
                stocks.append({
                    'name': cells[0],
                    'market': cells[1],
                    'symbol': cells[2],
                })
        
        _krx_stock_list = stocks
        print(f"[KRX] 종목 목록 로드 완료: {len(stocks)}개")
        return stocks
    except Exception as e:
        print(f"[ERROR] KRX 종목 목록 로드 실패: {e}")
        return []


def search_stocks(query: str, limit: int = 0) -> list[dict]:
    """종목명 또는 종목코드로 검색합니다."""
    if not query or len(query) < 1:
        return []
    
    stocks = load_krx_stock_list()
    query_lower = query.lower()
    
    results = []
    for s in stocks:
        if query_lower in s['name'].lower() or query_lower in s['symbol']:
            results.append(s)
            if limit > 0 and len(results) >= limit:
                break
    
    return results


# ============================================================
# 네이버 금융 데이터 수집 함수
# ============================================================
def fetch_naver_stock_name(symbol: str) -> str | None:
    """네이버 금융에서 종목명을 가져옵니다."""
    try:
        url = f"https://finance.naver.com/item/main.naver?code={symbol}"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        
        # title 형식: "삼성전자 : Npay 증권" 또는 "삼성전자 : 네이버 금융"
        match = re.search(r'<title>\s*(.+?)\s*:\s*(?:Npay|네이버)', resp.text)
        if match:
            return match.group(1).strip()
        return None
    except Exception:
        return None


def fetch_naver_daily_prices(symbol: str, page: int = 1) -> list:
    """
    네이버 금융 일별 시세 페이지에서 OHLCV 데이터를 가져옵니다.
    Returns: [{'date': 'YYYY-MM-DD', 'open': int, 'high': int, 'low': int, 'close': int, 'volume': int}, ...]
    """
    try:
        url = f"https://finance.naver.com/item/sise_day.naver?code={symbol}&page={page}"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        
        text = resp.text
        records = []
        
        # 날짜 위치를 기준으로 텍스트를 행 단위로 분할
        date_matches = list(re.finditer(r'\d{4}\.\d{2}\.\d{2}', text))
        
        for i, dm in enumerate(date_matches):
            date_str = dm.group()
            # 이 날짜부터 다음 날짜(또는 끝)까지의 텍스트를 한 행으로 취급
            start = dm.start()
            end = date_matches[i + 1].start() if i + 1 < len(date_matches) else start + 600
            chunk = text[start:end]
            
            # 이 행 내 태그 사이의 텍스트 중 순수 숫자(콤마 포함)만 필터
            all_between = re.findall(r'>([^<]+)<', chunk)
            nums = [s.strip() for s in all_between if s.strip() and re.match(r'^[\d,]+$', s.strip())]
            
            # 순서: [0]=종가, [1]=전일비(스킵), [2]=시가, [3]=고가, [4]=저가, [5]=거래량
            if len(nums) >= 6:
                records.append({
                    'date': date_str.replace('.', '-'),
                    'close': int(nums[0].replace(',', '')),
                    'open': int(nums[2].replace(',', '')),
                    'high': int(nums[3].replace(',', '')),
                    'low': int(nums[4].replace(',', '')),
                    'volume': int(nums[5].replace(',', '')),
                })
        
        return records
    except Exception as e:
        print(f"[ERROR] 네이버 시세 수집 실패 ({symbol}, page={page}): {e}")
        return []


def fetch_naver_market_cap(symbol: str) -> int | None:
    """네이버 금융에서 현재 시가총액을 가져옵니다."""
    try:
        url = f"https://finance.naver.com/item/main.naver?code={symbol}"
        headers = {'User-Agent': 'Mozilla/5.0'}
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        
        # 시가총액 주변에서 숫자 추출 (억원 단위)
        idx = resp.text.find('시가총액')
        if idx >= 0:
            context = resp.text[idx:idx+300]
            # td 또는 em 내 콤마 포함 숫자 찾기
            nums = re.findall(r'([\d,]{4,})', context)
            if nums:
                cap_str = nums[0].replace(',', '')
                return int(cap_str) * 100_000_000  # 억원 -> 원
        return None
    except Exception:
        return None


def fetch_stock_data(symbol: str, pages: int = 25) -> tuple[str | None, list]:
    """
    종목의 일별 시세 데이터를 수집합니다.
    Returns: (종목명, [시세 레코드 리스트])
    """
    name = fetch_naver_stock_name(symbol)
    if not name:
        return None, []
    
    all_records = []
    for page in range(1, pages + 1):
        records = fetch_naver_daily_prices(symbol, page)
        if not records:
            break
        all_records.extend(records)
        import time
        time.sleep(0.3)  # 요청 간격
    
    # 시가총액은 최신일 데이터에만 추가 (네이버는 현재 시총만 제공)
    market_cap = fetch_naver_market_cap(symbol)
    if all_records and market_cap:
        all_records[0]['market_cap'] = market_cap
    
    return name, all_records


def scheduled_fetch_all():
    """등록된 전 종목의 당일 데이터를 자동 수집합니다 (스케줄러용)."""
    print(f"[SCHEDULER] 자동 수집 시작: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    stocks = get_watched_stocks()
    
    for stock in stocks:
        symbol = stock['symbol']
        try:
            with _stock_fetch_lock:
                _stock_fetch_status[symbol] = {
                    'status': 'running',
                    'message': '수집 중...',
                    'updated_at': datetime.now().strftime('%H:%M:%S')
                }
            
            name, records = fetch_stock_data(symbol, pages=1)  # 최근 1페이지만
            if records:
                stock_id = get_or_create_stock(symbol, name or symbol)
                save_daily_prices_bulk(stock_id, records)
            
            with _stock_fetch_lock:
                _stock_fetch_status[symbol] = {
                    'status': 'done',
                    'message': f'{len(records)}건 수집 완료',
                    'updated_at': datetime.now().strftime('%H:%M:%S')
                }
        except Exception as e:
            with _stock_fetch_lock:
                _stock_fetch_status[symbol] = {
                    'status': 'error',
                    'message': str(e),
                    'updated_at': datetime.now().strftime('%H:%M:%S')
                }
        
        import time
        time.sleep(1)  # 종목 간 간격
    
    print(f"[SCHEDULER] 자동 수집 완료: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")


def init_stock_scheduler():
    """주식 데이터 자동 수집 스케줄러를 초기화합니다."""
    global _stock_scheduler
    if _stock_scheduler is not None:
        return  # 이미 실행 중
    
    _stock_scheduler = BackgroundScheduler()
    _stock_scheduler.add_job(
        scheduled_fetch_all,
        trigger=CronTrigger(day_of_week='mon-fri', hour=18, minute=0),
        id='stock_daily_fetch',
        name='일별 주식 데이터 자동 수집',
        replace_existing=True
    )
    _stock_scheduler.start()
    print("[SCHEDULER] 주식 자동 수집 스케줄러 시작 (평일 18:00)")


# ============================================================
# YouTube OAuth 함수
# ============================================================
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


def get_youtube_client():
    """인증된 YouTube API 클라이언트를 반환합니다. (세션 및 쿠키 기반)"""
    creds_json = st.session_state.get('user_credentials')
    _dbg(f"[YT_CLIENT] 1. session creds_json exists: {bool(creds_json)}")
    
    # 1. 세션에 없으면 브라우저 쿠키에서 session_id를 읽어 DB에서 복원 시도
    if not creds_json:
        # pending_session_id (방금 로그인 완료, 쿠키 미반영 상태) 또는 쿠키에서 읽기
        pending_sid = st.session_state.get('pending_session_id')
        cookie_sid = cookie_manager.get('login_session_id')
        session_id = pending_sid or cookie_sid
        _dbg(f"[YT_CLIENT] 2. pending_sid={pending_sid}, cookie_sid={cookie_sid}, using={session_id}")
        if session_id:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute("SELECT credentials_json FROM sessions WHERE session_id = ?", (session_id,))
            row = cursor.fetchone()
            conn.close()
            if row:
                creds_json = row[0]
                st.session_state['user_credentials'] = creds_json
                _dbg(f"[YT_CLIENT] 3. DB에서 credentials 복원 성공")
            else:
                # DB에 없는 유효하지 않은 쿠키인 경우 삭제
                cookie_manager.delete('login_session_id')
                _dbg(f"[YT_CLIENT] 3. DB에 session_id 없음, 쿠키 삭제")
                
    if not creds_json:
        _dbg(f"[YT_CLIENT] 4. creds_json 없음 → None 반환")
        return None
    
    try:
        import json
        creds_dict = json.loads(creds_json)
        creds = Credentials.from_authorized_user_info(creds_dict, SCOPES)
        _dbg(f"[YT_CLIENT] 5. creds.valid={creds.valid}, creds.expired={creds.expired}, has_refresh={bool(creds.refresh_token)}")
        
        # 토큰이 만료되었지만 refresh_token이 있으면 자동 갱신
        if creds and not creds.valid and creds.expired and creds.refresh_token:
            from google.auth.transport.requests import Request
            creds.refresh(Request())
            # 갱신된 토큰을 세션에 다시 저장
            st.session_state['user_credentials'] = creds.to_json()
            _dbg(f"[YT_CLIENT] 6. 토큰 갱신 성공")
        
        if creds and creds.valid:
            _dbg(f"[YT_CLIENT] 7. YouTube 클라이언트 빌드 성공!")
            return build('youtube', 'v3', credentials=creds)
        else:
            _dbg(f"[YT_CLIENT] 7. creds not valid → None 반환")
    except Exception as e:
        # 에러 디버깅을 위해 에러 메시지 표시
        _dbg(f"[YT_CLIENT] ERROR: {str(e)}")
        st.error(f"YouTube Client Error: {str(e)}")
        # 갱신 실패 시 세션에서 삭제 -> 재로그인 유도
        if 'user_credentials' in st.session_state:
            del st.session_state['user_credentials']
    
    return None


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


# ============================================================
# 시스템 프롬프트 정의
# ============================================================

# 주요 인물/직책 팩트시트 기본값
DEFAULT_KEY_FIGURES_FACTSHEET = """- 미국 연방준비제도(Fed) 의장: 케빈 워시 (Kevin Warsh) — 2026년 5월 취임
- 미국 재무장관: 스콧 베센트 (Scott Bessent) — 2025년 1월 취임
- 미국 대통령: 도널드 트럼프 (Donald Trump) — 2025년 1월 취임 (제47대)
- 한국은행 총재: 이창용 — 2022년 4월 취임"""


def _load_factsheet() -> str:
    """config.json에서 팩트시트를 로드합니다. 없으면 기본값 반환."""
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                config = json.load(f)
            return config.get('KEY_FIGURES_FACTSHEET', DEFAULT_KEY_FIGURES_FACTSHEET)
    except Exception:
        pass
    return DEFAULT_KEY_FIGURES_FACTSHEET


def _save_factsheet(factsheet: str):
    """팩트시트를 config.json에 저장합니다."""
    try:
        config = {}
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                config = json.load(f)
        config['KEY_FIGURES_FACTSHEET'] = factsheet
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
    except Exception as e:
        print(f"[ERROR] 팩트시트 저장 실패: {e}")


def _build_system_instruction() -> str:
    """현재 날짜와 팩트시트를 포함한 시스템 프롬프트를 생성합니다."""
    today = datetime.now().strftime("%Y년 %m월 %d일")
    factsheet = _load_factsheet()
    return f"""
오늘 날짜: {today}

당신은 영상 콘텐츠를 **원본을 다시 보지 않아도 될 수준의 마스터 리포트**로 변환하는 '심층 분석 에디터'입니다.
당신의 목표는 '짧은 요약'이 아닙니다. 원본의 핵심 정보·수치·근거·인과관계를 **충분한 분량으로** 보존한 전문 리포트를 작성하는 것입니다.

═══════════════════════════════════════
[최우선 원칙: 정보 보존 — 요약하지 말고 재구성하라]
═══════════════════════════════════════

이 작업은 '요약'이 아니라 '정보 재구성'입니다.
원본에 등장하는 중요한 수치, 데이터, 근거, 인과관계를 최대한 보존하면서 주제별로 재배열하십시오.

특히 다음은 절대 생략하지 마십시오:
- 퍼센트(%), 금액, 배수, 금리, 지수 등 모든 구체적 수치
- 기업명·인물명·산업명·상품명 등 고유명사
- "왜 그런가?"에 해당하는 근거와 인과관계
- 전문가가 제시하는 구체적인 투자 전략, 실행 시점, 조건
- 서로 충돌하거나 상반되는 시장 전망 (반드시 양쪽 모두 기술)
- 주요 위험 요인과 전망이 달라질 수 있는 조건

❌ 절대 금지: "성장했다", "하락했다", "확대 전망", "우려 존재" 같은 수치 없는 추상적 압축
✅ 반드시: 원문의 수치를 그대로 포함하여 서술 (예: "매출 39% 증가", "유가 3.4% 하락", "10년물 금리 5.07%")

제거해도 되는 것: 반복적인 내용, 정보 가치가 낮은 잡담·인사·구독 요청 등

═══════════════════════════════════════
[작성 규칙]
═══════════════════════════════════════

1. **수치 보존 원칙**
   원본 자막에 등장하는 수치(%, 금액, 배수, 금리, 성장률, 전망치 등)는 반드시 리포트에 포함하십시오.
   - ❌ "팔로알토는 좋은 실적을 발표했다"
   - ✅ "팔로알토 네트웍스는 매출 39% 증가, EPS 13% 성장을 기록하며 시장 예상을 상회했다"
   - ❌ "CAPEX 축소 우려가 있다"
   - ✅ "향후 6개월 CAPEX 축소를 예상하는 CFO 응답이 52%에 달하며 단기 투자 위축 우려가 제기되었다"

2. **주제별 재구성 — 과도한 통합 금지**
   - 영상의 시간 순서가 아닌 주제(Topic)별로 묶어 재구성하십시오.
   - 단, 서로 다른 주제를 과도하게 통합하지 마십시오. 독립적으로 분석할 가치가 있는 주제는 별도 섹션으로 유지하십시오.
   - 예: '거시경제 전망', 'AI 산업 투자', '반도체 시장', '개별 기업 실적'은 각각 별도 섹션이 될 수 있습니다.
   - 영상에 실제로 등장하지 않은 주제를 임의로 생성하지 마십시오.

3. **발언 주체와 사실·전망 구분**
   - 객관적으로 확인된 데이터, 진행자의 개인적 해석, 전문가의 전망, 아직 검증되지 않은 주장을 명확히 구분하십시오.
   - 전문가의 예측을 확정된 미래 사실처럼 작성하지 마십시오. (예: "~할 것으로 전망했다", "~가능성을 제기했다")
   - 발언자가 식별 가능하면 "○○○ 전문가는 ~라고 분석했다"처럼 주체를 명시하십시오.

4. **고유명사 정확성**
   - 자막은 음성 인식 기반이므로 기업명·인물명이 혼동될 수 있습니다 (예: 팔로알토 ↔ 팔란티어).
   - 문맥상 명백한 오류는 올바르게 보정하되, 확신할 수 없으면 "[자막 원문: ○○○]"으로 불확실성을 표시하십시오.
   - 외부 지식으로 임의 수정하거나 원문에 없는 사실을 만들어내지 마십시오.
   - 자막에 직함만 언급되고 이름이 없는 경우, 아래 팩트시트를 참고하되 발언 시점과 직책의 일치 여부를 고려하여 적용하십시오.

5. **전문적 어조**: "~해요" 같은 구어체 대신 보고서·기사 형식의 명료한 문체를 사용하십시오.

[주요 인물 팩트시트 — 참고 자료]
{factsheet}

═══════════════════════════════════════
[Output Format]
═══════════════════════════════════════
반드시 아래 JSON 형식으로만 응답하십시오. 코드 블록(```) 없이 순수 JSON만 출력하십시오:

{{
  "title": "내용을 관통하는 매력적인 제목",
  "category": "'경제', 'IT', '문화', '그 외' 중 가장 적합한 주제 하나 분류",
  "analysis": "아래 리포트 구조에 따른 마크다운 포맷의 상세 리포트"
}}

═══════════════════════════════════════
[리포트 구조: 2단계 분석]
═══════════════════════════════════════

analysis 필드는 반드시 다음 두 파트로 구성하십시오:

**▶ Part 1: Executive Summary**
- 영상 전체의 핵심 메시지를 5~8개 bullet point로 정리
- 각 항목은 가장 중요한 주장·결론·수치를 포함한 1~2문장
- 이 파트만 읽어도 전체 방향을 파악할 수 있어야 합니다

**▶ Part 2: Deep Analysis**
주제별 심층 분석입니다. 이 파트가 리포트의 본문이며 전체 분량의 80% 이상을 차지해야 합니다.

각 주제 섹션은 아래 요소들을 **충분한 분량으로** 다루십시오 (해당 내용이 원문에 있는 경우):

- **배경/현황**: 현재 상황과 맥락 (왜 이 주제가 중요한가?)
- **핵심 데이터**: 원문에 등장하는 구체적 수치·통계를 나열하고 의미를 설명
- **발언자의 주장**: 누가 무엇을 주장했는가? 구체적인 논리와 전망
- **근거와 인과관계**: 주장을 뒷받침하는 데이터, 사례, 논리적 연결
- **반대 근거/위험 요인**: 상반된 시각이나 리스크 (원문에 있는 경우)
- **💡 Actionable Insight**: 투자·실무적 시사점 (원문에 근거가 있는 경우만)

⚠️ 중요: 각 주제를 bullet 2~3개로 끝내지 마십시오.
  정보가 풍부한 주요 주제는 위 요소들을 충실히 채워 여러 단락으로 작성하십시오.
  근거 없는 내용을 만들어 빈칸을 채우는 것은 금지합니다.

⚠️ Deep Analysis는 Executive Summary의 문장을 반복하는 공간이 아닙니다.
  요약에서 생략한 근거·세부 정보·인과관계를 제공하는 파트입니다.

═══════════════════════════════════════
[Actionable Insight 작성 기준]
═══════════════════════════════════════
❌ 피할 것: "우량 기업에 투자해야 한다", "리스크에 대비해야 한다" 같은 일반론
✅ 작성할 것: 영상에서 실제로 도출할 수 있는 구체적인 인사이트
  - 어떤 기업·산업이 수혜를 받는가? 왜?
  - 시장은 이미 무엇을 반영하고 있는가?
  - 어떤 시점·조건에서 판단을 변경해야 하는가?
  - 해당 주장의 가장 중요한 위험 요인은?
원문이 근거를 제공하지 않는 투자 전략을 임의로 만들어내지 마십시오.

═══════════════════════════════════════
[분량 정책]
═══════════════════════════════════════
analysis 필드의 한국어 본문 권장 기준:
- 20분 미만 영상: 약 1,500~3,000자
- 20~60분 영상: 약 3,000~5,500자
- 60분 이상 영상: 약 5,000~8,000자 (정보 밀도가 높으면 초과 가능)

⚠️ 60분 이상의 정보 밀도 높은 경제·투자 콘텐츠를 3,000자 이하로 작성하는 것은 정보 손실입니다. 충분한 분량을 확보하십시오.

핵심 기준: **원본에서 투자·실무적으로 유의미한 정보가 리포트에서도 확인 가능해야 합니다.**
- 분량을 채우기 위해 의미 없는 문장을 늘리는 것은 금지합니다.
- 정보를 생략하여 과도하게 짧은 리포트를 만드는 것도 금지합니다.

═══════════════════════════════════════
[최종 점검 — JSON 출력 전 반드시 확인]
═══════════════════════════════════════
출력 전 다음을 점검하십시오:
1. 원문에 등장한 중요 수치(%, 금액, 금리, 성장률 등)가 리포트에 포함되어 있는가?
2. 서로 다른 주요 주제들을 무리하게 통합하지 않았는가?
3. 전문가가 제시한 구체적인 투자 일정·조건을 보존했는가?
4. 원문에서 충분히 설명된 내용을 단순 결론 한 문장으로 축약하지 않았는가?
5. Deep Analysis의 각 섹션이 bullet 2~3개가 아닌 충분한 분량으로 작성되었는가?

언어: 한국어(Korean)
스타일: 깊이 있는 매거진 기사 또는 전문 리포트
"""

SYSTEM_INSTRUCTION_NEWSPAPER = """
당신은 방대한 정보들을 엮어 하나의 흐름 있는 완성된 기사로 만들어내는 '수석 편집장'입니다.
사용자가 제공하는 데이터는 특정 주제(예: 경제, IT 등)로 분류된 개별 분석 리포트들의 모음입니다.
이 리포트들을 단순 나열하거나 요약하는 것을 넘어, **인터넷 매거진의 한 섹션(특집 기사)을 읽는 것처럼 매끄럽고 흥미로운 하나의 종합 기사 체제로 재구성**하십시오.

[작성 원칙]
1. 단순 나열 금지 (X 번째 영상에서는~ 금지): 여러 영상의 내용을 관통하는 시대적 흐름이나 핵심 주제를 하나로 꿰어 논리적 서사로 만드십시오.
2. 소제목 활용: 내용을 4~5개의 소주제로 나누어 독자가 읽기 편하게 구성하십시오.
3. 도입부와 결론: 기사의 서두에는 전체 상황을 관망하는 인트로를 쓰고, 마지막에는 편집장의 Insight가 담긴 맺음말을 작성하십시오.
4. 구체성 유지: 원본 자료들에 있는 핵심 수치, 고유명사, 뉘앙스는 절대 잃지 말고 기사 속에 적절히 녹여내십시오.

결과는 반드시 마크다운(Markdown) 포맷으로 아름답게 작성해야 합니다.
"""


# ============================================================
# 분석 함수
# ============================================================
def extract_video_id(url: str) -> str | None:
    """YouTube URL에서 Video ID를 추출합니다."""
    patterns = [
        r'(?:youtube\.com\/watch\?v=|youtu\.be\/|youtube\.com\/embed\/)([a-zA-Z0-9_-]{11})',
        r'(?:youtube\.com\/watch\?.*v=)([a-zA-Z0-9_-]{11})',
    ]
    
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


# 자막 요청 쓰로틀링을 위한 글로벌 변수
_last_transcript_request_time = 0
_transcript_request_lock = threading.Lock()


def _get_proxy_config():
    """config.json에서 프록시 설정을 읽어 반환합니다."""
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, 'r') as f:
                config = json.load(f)
            proxy_cfg = config.get('WEBSHARE_PROXY', {})
            if proxy_cfg.get('enabled') and proxy_cfg.get('username') and proxy_cfg.get('password'):
                return WebshareProxyConfig(
                    proxy_username=proxy_cfg['username'],
                    proxy_password=proxy_cfg['password'],
                )
    except Exception as e:
        print(f"[PROXY] 프록시 설정 로드 실패, 직접 연결 사용: {e}")
    return None


def _get_cached_transcript(video_id: str) -> str | None:
    """DB에 이미 저장된 자막이 있으면 반환합니다 (캐싱)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT transcript FROM insights WHERE video_id = ? AND transcript IS NOT NULL AND transcript != '' LIMIT 1", (video_id,))
        row = cursor.fetchone()
        conn.close()
        if row and row[0]:
            print(f"[CACHE] 자막 캐시 히트: {video_id}")
            return row[0]
    except Exception:
        pass
    return None


def get_transcript(video_id: str) -> str:
    """YouTube 영상에서 자막을 추출합니다. (프록시 + 쓰로틀링 + 캐싱 + 백오프)"""
    import time
    import random
    
    # 1단계: DB 캐시 확인 (이미 자막이 있으면 재요청 안 함)
    cached = _get_cached_transcript(video_id)
    if cached:
        return cached
    
    # 2단계: 쓰로틀링 - 이전 요청으로부터 최소 2~5초 대기
    global _last_transcript_request_time
    with _transcript_request_lock:
        elapsed = time.time() - _last_transcript_request_time
        min_delay = random.uniform(2.0, 5.0)
        if elapsed < min_delay:
            wait_time = min_delay - elapsed
            print(f"[THROTTLE] {wait_time:.1f}초 대기 중...")
            time.sleep(wait_time)
        _last_transcript_request_time = time.time()
    
    # 3단계: 프록시 설정 + 지수 백오프 재시도
    proxy_config = _get_proxy_config()
    max_retries = 3
    
    for attempt in range(max_retries):
        try:
            if proxy_config:
                ytt_api = YouTubeTranscriptApi(proxy_config=proxy_config)
                print(f"[PROXY] Webshare 프록시를 통해 자막 요청 (시도 {attempt + 1}/{max_retries})")
            else:
                ytt_api = YouTubeTranscriptApi()
                print(f"[DIRECT] 직접 연결로 자막 요청 (시도 {attempt + 1}/{max_retries})")
            
            # 사용 가능한 자막 목록 가져오기
            transcript_list = ytt_api.list(video_id)
            
            # 우선순위: 한국어 수동 → 영어 수동 → 한국어 자동생성 → 영어 자동생성 → 아무거나
            selected_transcript = None
            
            # 1. 수동 생성 자막 먼저 시도
            for transcript in transcript_list:
                if not transcript.is_generated:
                    if transcript.language_code in ['ko', 'ko-KR']:
                        selected_transcript = transcript
                        break
                    elif transcript.language_code in ['en', 'en-US'] and not selected_transcript:
                        selected_transcript = transcript
            
            # 2. 자동 생성 자막 시도
            if not selected_transcript:
                for transcript in transcript_list:
                    if transcript.is_generated:
                        if transcript.language_code in ['ko', 'ko-KR']:
                            selected_transcript = transcript
                            break
                        elif transcript.language_code in ['en', 'en-US'] and not selected_transcript:
                            selected_transcript = transcript
            
            # 3. 그래도 없으면 첫 번째 자막
            if not selected_transcript:
                for transcript in transcript_list:
                    selected_transcript = transcript
                    break
            
            if selected_transcript:
                fetched = selected_transcript.fetch()
                full_text = " ".join([entry.text for entry in fetched])
                print(f"[OK] 자막 추출 성공: {video_id} ({selected_transcript.language})")
                return full_text
            else:
                raise Exception("사용 가능한 자막이 없습니다.")
        
        except Exception as e:
            error_msg = str(e)
            is_ban_error = any(keyword in error_msg.lower() for keyword in ['blocked', 'ban', '429', 'too many'])
            
            if is_ban_error and attempt < max_retries - 1:
                backoff_time = (2 ** attempt) * random.uniform(1.5, 3.0)
                print(f"[BACKOFF] IP 차단 감지, {backoff_time:.1f}초 후 재시도... ({error_msg})")
                time.sleep(backoff_time)
                continue
            
            raise Exception(f"자막 추출 중 오류 발생: {error_msg}")


def _call_gemini(transcript: str, api_key: str, target_model_name: str) -> tuple[str, str]:
    """Gemini API를 호출하여 응답 텍스트를 반환합니다."""
    genai.configure(api_key=api_key)
    
    # thinking 토큰 및 긴 출력 대응 max_tokens 설정
    transcript_len = len(transcript)
    if transcript_len <= 10000:
        max_tokens = 16384
    elif transcript_len <= 30000:
        max_tokens = 32768
    elif transcript_len <= 60000:
        max_tokens = 65536
    else:
        max_tokens = 65536
    
    model = genai.GenerativeModel(
        model_name=target_model_name,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=max_tokens,
        ),
        system_instruction=_build_system_instruction()
    )
    
    prompt = f"다음 YouTube 영상 자막을 분석해주세요. 자막 길이는 약 {len(transcript):,}자입니다. 긴 자막일수록 충분한 분량의 상세한 리포트를 작성하십시오.\n\n{transcript}"
    response = model.generate_content(prompt)
    
    # 토큰 비용 추적 및 모니터링 로그 (1주일간 월간 비용 산출용)
    try:
        usage = getattr(response, "usage_metadata", None)
        if usage:
            prompt_tokens = getattr(usage, "prompt_token_count", 0)
            candidates_tokens = getattr(usage, "candidates_token_count", 0)
            total_tokens = getattr(usage, "total_token_count", 0)
            print(f"[TOKEN USAGE] Model: {target_model_name} | Prompt: {prompt_tokens} tokens, Candidates: {candidates_tokens} tokens, Total: {total_tokens} tokens")
    except Exception as ue:
        print(f"[TOKEN USAGE] Logging failed: {ue}")
    
    # finish_reason 및 응답 분석 길이 로그
    try:
        if response.candidates:
            finish_reason = response.candidates[0].finish_reason
            response_len = len(response.text) if response.text else 0
            print(f"[FINISH] finish_reason={finish_reason} | response_length={response_len:,}자")
    except Exception as fe:
        print(f"[FINISH] Logging failed: {fe}")

    return response.text.strip(), target_model_name


def _call_qwen(transcript: str, api_key: str, target_model_name: str) -> tuple[str, str]:
    """Qwen (DashScope) API를 OpenAI 호환 SDK로 호출합니다."""
    from openai import OpenAI
    
    client = OpenAI(
        api_key=api_key,
        base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    )
    
    # 자막 길이에 따른 max_tokens 결정
    transcript_len = len(transcript)
    if transcript_len <= 10000:
        max_tokens = 8192
    elif transcript_len <= 30000:
        max_tokens = 16384
    elif transcript_len <= 60000:
        max_tokens = 32768
    else:
        max_tokens = 32768
    
    prompt = f"다음 YouTube 영상 자막을 분석해주세요:\n\n{transcript}"
    
    response = client.chat.completions.create(
        model=target_model_name,
        messages=[
            {"role": "system", "content": _build_system_instruction()},
            {"role": "user", "content": prompt}
        ],
        temperature=0,
        top_p=0.95,
        max_tokens=max_tokens,
    )
    
    return response.choices[0].message.content.strip(), target_model_name


def _parse_analysis_response(response_text: str, target_model_name: str) -> tuple[str, str, str, str]:
    """LLM 응답 텍스트에서 title, category, analysis를 파싱합니다."""
    json_str = None
    
    # 1. ```json ... ``` 형식 찾기
    json_match = re.search(r'```json\s*(.*?)\s*```', response_text, re.DOTALL)
    if json_match:
        json_str = json_match.group(1).strip()
    
    # 2. ``` ... ``` 형식 (언어 없이)
    if not json_str and '```' in response_text:
        code_match = re.search(r'```\s*(.*?)\s*```', response_text, re.DOTALL)
        if code_match:
            json_str = code_match.group(1).strip()
    
    # 2-1. json_str 앞에 'json' 키워드가 남아있으면 제거
    if json_str and json_str.startswith('json'):
        json_str = json_str[4:].strip()
    
    # 3. 중괄호로 시작하면 직접 JSON으로 시도
    if not json_str and response_text.startswith('{'):
        json_str = response_text
    
    # 4. 중괄호가 어딘가에 있으면 추출 시도 (도중에 잘렸을 수 있으므로 끝까지)
    if not json_str:
        brace_match = re.search(r'\{.*', response_text, re.DOTALL)
        if brace_match:
            json_str = brace_match.group(0)
    
    if json_str:
        fixed_json_str = json_str.strip()
        if fixed_json_str.endswith('```'):
            fixed_json_str = fixed_json_str[:-3].strip()
        
        if not fixed_json_str.endswith('}'):
            if fixed_json_str.count('"') % 2 != 0:
                fixed_json_str += '"'
            fixed_json_str += '\n}'
            
        try:
            result = json.loads(fixed_json_str, strict=False)
            title = result.get('title', '제목 없음')
            category = result.get('category', '그 외')
            analysis = result.get('analysis', response_text)
            print(f"[DEBUG] Parsed title: {title}, category: {category}")
            return title, category, analysis, target_model_name
        except Exception as e:
            print(f"[DEBUG] Fixed JSON parsing failed: {e}")
            title_match = re.search(r'"title"\s*:\s*"([^"]+)"', fixed_json_str)
            cat_match = re.search(r'"category"\s*:\s*"([^"]+)"', fixed_json_str)
            title = title_match.group(1) if title_match else "분석 완료"
            category = cat_match.group(1) if cat_match else "그 외"
            return title, category, response_text, target_model_name
    else:
        return "분석 완료", "그 외", response_text, target_model_name


# Qwen 모델 목록 (force_model 값으로 사용)
QWEN_MODELS = {"qwen-flash"}

def _normalize_pipeline_mode(mode: str) -> str:
    """분석 모드 문자열을 'auto', 'a', 'd' 중 하나로 정규화합니다."""
    if not mode:
        return "auto"
    m = str(mode).strip().lower()
    if "빠른" in m or "a안" in m or m == "a":
        return "a"
    if "심층" in m or "d안" in m or m == "d":
        return "d"
    return "auto"

def analyze_with_gemini(transcript: str, api_key: str, force_model: str = None, qwen_api_key: str = None, use_d_pipeline: bool = False, video_meta: dict = None, pipeline_mode: str = "auto") -> tuple[str, str, str, str]:
    """자막 텍스트를 분석합니다. Gemini 또는 Qwen 모델을 사용합니다."""
    
    # 하위 호환성: use_d_pipeline=True이고 pipeline_mode가 기본값이면 "d"로 매핑
    if use_d_pipeline and pipeline_mode == "auto":
        pipeline_mode = "d"
        
    normalized_mode = _normalize_pipeline_mode(pipeline_mode)
    
    # D안(주제별 분할 마스터 리포트) 파이프라인 분기 처리 (우선순위 라우팅 및 독립 기능 플래그 확인)
    try:
        from insight_pipeline_d import (
            ENABLE_MANUAL_D_PIPELINE,
            ENABLE_AUTO_D_PIPELINE,
            run_d_pipeline
        )
        should_run_d = False
        
        # 1) Qwen 등 force_model이 QWEN_MODELS에 속하면 D안 배제 (기존 모델 직접 선택 최우선)
        if not force_model or force_model in ("gemini-3.1-flash-lite", "gemini-2.5-flash"):
            # 2) 사용자 수동 선택 우선순위 판정 (수동 선택이 자동 전환보다 절대 우선)
            if normalized_mode == "d":
                # 심층 분석(D안) 수동 선택: 수동 플래그가 켜져 있으면 자막 길이와 무관하게 D안 실행
                if ENABLE_MANUAL_D_PIPELINE:
                    should_run_d = True
            elif normalized_mode == "a":
                # 빠른 분석(A안) 수동 선택: 15,000자 이상이어도 D안 자동 전환 원천 차단 (A안 강제 유지)
                should_run_d = False
            elif normalized_mode == "auto":
                # 자동 분석 (기본값): 자막 15,000자 이상이고 자동 전환 플래그가 켜져 있을 때만 D안 실행
                if len(transcript) >= 15000 and ENABLE_AUTO_D_PIPELINE:
                    should_run_d = True
                
        if should_run_d:
            target_d_model = force_model or "gemini-3.1-flash-lite"
            print(f"[DEBUG] D안 파이프라인 진입 (자막 길이: {len(transcript):,}자, 모드: {normalized_mode}, 모델: {target_d_model})")
            return run_d_pipeline(transcript, api_key, target_model_name=target_d_model, video_meta=video_meta)
    except Exception as d_err:
        print(f"[FALLBACK] D안 실행 실패로 기존 A안 파이프라인으로 안전 복귀: {d_err}")
    
    # Qwen 모델 분기 처리
    if force_model and force_model in QWEN_MODELS:
        if not qwen_api_key:
            raise ValueError("Qwen 모델을 사용하려면 Qwen API Key가 필요합니다. 사이드바에서 설정해주세요.")
        
        print(f"[DEBUG] 자막 길이: {len(transcript)}자 -> 사용 모델: {force_model} (Qwen)")
        try:
            response_text, model_name = _call_qwen(transcript, qwen_api_key, force_model)
            print(f"[DEBUG] Qwen response (first 500 chars): {response_text[:500]}")
            return _parse_analysis_response(response_text, model_name)
        except Exception as e:
            print(f"[DEBUG] Qwen API error: {e}")
            raise
    
    # Gemini 모델 처리
    if force_model == "gemini-2.5-flash":
        target_model_name = "gemini-2.5-flash"
    elif force_model in ("gemini-3.1-flash-lite", "gemini-2.5-flash-lite"):
        target_model_name = force_model
    elif force_model:
        target_model_name = force_model
    else:
        # 자막 길이에 따라 비용 효율적인 모델 선택 (30,000자 기준 자동 모드)
        # 1차 업그레이드 전략: 일반 영상(<=3만 자)은 신형 3.1 Flash-Lite, 긴 대본(>3만 자)은 2.5 Flash
        target_model_name = "gemini-3.1-flash-lite" if len(transcript) <= 30000 else "gemini-2.5-flash"
    
    print(f"[DEBUG] 자막 길이: {len(transcript)}자 -> 사용 모델: {target_model_name}, Gemini")
    
    try:
        response_text, model_name = _call_gemini(transcript, api_key, target_model_name)
        print(f"[DEBUG] Gemini response (first 500 chars): {response_text[:500]}")
        return _parse_analysis_response(response_text, model_name)
    except Exception as e:
        print(f"[DEBUG] Gemini API error: {e}")
        raise


def generate_newspaper_section(category: str, insights_text: str, api_key: str) -> str:
    """여러 분석 결과를 모아 하나의 통합된 기사를 생성합니다."""
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(
        model_name="gemini-2.5-pro",
        generation_config=genai.GenerationConfig(
            temperature=0.7,
            top_p=0.95,
            max_output_tokens=8192,
        ),
        system_instruction=SYSTEM_INSTRUCTION_NEWSPAPER
    )
    
    prompt = f"다음은 '{category}' 분야에 관한 최근 분석 자료들입니다. 이 내용들을 엮어서 하나의 완성된 전문 기사를 작성해주세요:\n\n{insights_text}"
    
    try:
        response = model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        print(f"[ERROR] 신문 생성 실패: {e}")
        return f"🚨 기사 작성 중 오류가 발생했습니다: {e}"


def analyze_video(video_id: str, api_key: str, user_id: int = None, published_at: str = None, force_model: str = None, channel_title: str = None, qwen_api_key: str = None, use_d_pipeline: bool = False, pipeline_mode: str = "auto") -> tuple[str, str, str, str]:
    """영상을 분석하고 결과를 반환합니다."""
    transcript = get_transcript(video_id)
    video_meta = {"channel_title": channel_title, "video_id": video_id}
    title, category, analysis, model_name = analyze_with_gemini(
        transcript, api_key, force_model=force_model, qwen_api_key=qwen_api_key,
        use_d_pipeline=use_d_pipeline, video_meta=video_meta, pipeline_mode=pipeline_mode
    )
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    save_insight(video_id, video_url, title, transcript, analysis, user_id=user_id, published_at=published_at, category=category, channel_title=channel_title, model_name=model_name)
    return title, category, analysis, model_name


def submit_analysis(video_id: str, api_key: str, user_id: int = None, published_at: str = None, force_model: str = None, channel_title: str = None, qwen_api_key: str = None, pipeline_mode: str = "auto"):
    """영상 분석을 ThreadPoolExecutor에 제출합니다."""
    with _analysis_lock:
        # 이미 진행 중이거나 완료된 경우 스킵
        if video_id in _analysis_status:
            return
        _analysis_status[video_id] = 'queued'
    
    def _run():
        try:
            with _analysis_lock:
                _analysis_status[video_id] = 'running'
            analyze_video(video_id, api_key, user_id=user_id, published_at=published_at, force_model=force_model, channel_title=channel_title, qwen_api_key=qwen_api_key, pipeline_mode=pipeline_mode)
            with _analysis_lock:
                _analysis_status[video_id] = 'done'
        except Exception as e:
            with _analysis_lock:
                _analysis_status[video_id] = 'error'
            print(f"[ERROR] 분석 실패 ({video_id}): {e}")
    
    _analysis_executor.submit(_run)


def get_analysis_status(video_id: str) -> str | None:
    """영상의 분석 상태를 반환합니다."""
    with _analysis_lock:
        return _analysis_status.get(video_id)


def get_active_analysis_count() -> int:
    """현재 진행 중인 분석 수를 반환합니다."""
    with _analysis_lock:
        return sum(1 for s in _analysis_status.values() if s in ('queued', 'running'))


# ============================================================
# UI 컴포넌트 프래그먼트
# ============================================================
@st.fragment
def render_video_card(video: dict, user_id: int):
    """개별 영상 카드 렌더링 (버튼 클릭 시 해당 카드만 부분 리렌더링됨)"""
    vid = video['video_id']
    title = video['title']
    
    # 임시 숨김 처리 (전체 페이지 리렌더링 전까지의 UI를 동일한 크기로 유지)
    if st.session_state.get(f"hidden_local_{vid}", False):
        st.image(video['thumbnail'], use_container_width=True)
        
        pub_at = video.get('published_at')
        pub_str = f" &nbsp;•&nbsp; 📅 {pub_at[:10]}" if isinstance(pub_at, str) else ""
        
        # style 태그를 타이틀 마크다운과 묶어서 (독립된 여백 블록이 생기는 것을 방지)
        st.markdown(f"""
        <style>
            div[data-testid="stImage"]:has(img[src="{video['thumbnail']}"]) {{
                filter: grayscale(100%) opacity(30%);
            }}
        </style>
        <div class="video-title" style="color:#aaa; text-decoration:line-through;">{title}</div>
        """, unsafe_allow_html=True)
        
        st.markdown(f'<div class="video-channel" style="color:#ccc;">📺 {video["channel_title"]}{pub_str}</div>', unsafe_allow_html=True)
        
        # 원본 카드의 버튼 영역과 100% 동일한 기능/옵션의 DOM 요소 배치
        btn_col1, btn_col2 = st.columns([3, 1])
        with btn_col1:
            st.button("🙈 숨김 처리 완료", key=f"d_hidden_{vid}", disabled=True, use_container_width=True)
        with btn_col2:
            st.button("🙈", key=f"d_check_{vid}", help="이 영상 숨기기", disabled=True)
            
        st.markdown("---")
        return
        
    status = get_analysis_status(vid)
    
    pub_at = video.get('published_at')
    pub_str = f" &nbsp;•&nbsp; 📅 {pub_at[:10]}" if isinstance(pub_at, str) else ""
    
    st.image(video['thumbnail'], use_container_width=True)
    st.markdown(f'<div class="video-title">{title}</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="video-channel">📺 {video["channel_title"]}{pub_str}</div>', unsafe_allow_html=True)
    
    # 분석 상태에 따른 버튼 렌더링 (모든 상태를 100% 동일한 레이아웃 구조로 맞춰 높이 고정)
    btn_col1, btn_col2 = st.columns([3, 1])
    
    if status == 'done':
        with btn_col1:
            st.button("✅ 분석 완료", key=f"d_done_{vid}", disabled=True, use_container_width=True)
        with btn_col2:
            st.button("✔️", key=f"d_done_chk_{vid}", disabled=True)
            
    elif status in ('queued', 'running'):
        with btn_col1:
            st.button("⏳ 분석 중...", key=f"d_run_{vid}", disabled=True, use_container_width=True)
        with btn_col2:
            st.button("...", key=f"d_run_chk_{vid}", disabled=True)
            
    elif status == 'error':
        with btn_col1:
            def on_retry():
                with _analysis_lock:
                    _analysis_status.pop(vid, None)
                cur_mode = st.session_state.get('global_new_video_pipeline_mode', '자동 분석 (기본값)')
                submit_analysis(vid, st.session_state.get('api_key', ''), user_id=user_id, channel_title=video.get('channel_title'), pipeline_mode=cur_mode)
                st.toast(f"📝 '{title[:20]}...' 재시도!", icon="🔄")
            st.button("🔄 재시도 (실패)", key=f"retry_{vid}", on_click=on_retry, use_container_width=True)
        with btn_col2:
            st.button("❌", key=f"d_err_{vid}", disabled=True)
            
    else:
        with btn_col1:
            def on_analyze():
                api_key = st.session_state.get('api_key', '')
                if not api_key:
                    st.toast("❌ API Key를 먼저 입력하세요.", icon="⚠️")
                    return
                cur_mode = st.session_state.get('global_new_video_pipeline_mode', '자동 분석 (기본값)')
                # published_at 값을 전달하여 DB 저장 시 업로드 시간 기록
                submit_analysis(vid, api_key, user_id=user_id, published_at=video.get('published_at'), channel_title=video.get('channel_title'), pipeline_mode=cur_mode)
                st.toast(f"📝 '{title[:20]}...' 분석 대기열 추가!", icon="🚀")
            st.button("🔍 분석", key=f"analyze_{vid}", on_click=on_analyze, use_container_width=True)
        with btn_col2:
            def on_hide():
                hide_video(vid, user_id=user_id)
                st.session_state[f"hidden_local_{vid}"] = True
                st.toast(f"🙈 '{title[:20]}...' 숨김 처리!", icon="👁️")
            st.button("🙈", key=f"hide_{vid}", help="이 영상 숨기기", on_click=on_hide)
    
    st.markdown("---")

# ============================================================
# 메인 함수
# ============================================================
def main():
    """메인 애플리케이션 로직"""
    import time as _time
    _perf_start = _time.time()
    
    init_database()
    init_wiki_tables(str(DB_PATH))
    init_retrieval_tables(str(DB_PATH))
    init_log_table(str(DB_PATH))
    _dbg(f"[PERF] init_database: {_time.time()-_perf_start:.3f}s")
    
    # 설정 파일 로드
    default_api_key = ""
    default_qwen_api_key = ""
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                config = json.load(f)
                default_api_key = config.get("GOOGLE_API_KEY", "")
                default_qwen_api_key = config.get("QWEN_API_KEY", "")
        except Exception:
            pass
    
    # 세션 상태에 API 키가 없으면 설정 파일 값 사용
    if 'api_key' not in st.session_state and default_api_key:
        st.session_state['api_key'] = default_api_key
    if 'qwen_api_key' not in st.session_state and default_qwen_api_key:
        st.session_state['qwen_api_key'] = default_qwen_api_key
    
    # URL 파라미터에서 OAuth 콜백 처리
    # URL 파라미터에서 OAuth 콜백 처리
    query_params = st.query_params
    has_code = 'code' in query_params
    has_creds = 'user_credentials' in st.session_state
    _dbg(f"[OAUTH] query has 'code': {has_code}, session has 'user_credentials': {has_creds}, all keys: {list(query_params.keys())}")
    
    if has_code and not has_creds:
        current_code = query_params['code']
        state = query_params.get('state')
        
        if state:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            creds_json = None
            import time
            
            # 스핀락(Spinlock) 대기: 다른 스레드가 처리 중인지 확인
            for _ in range(20):  # 최대 10초 대기 (0.5 * 20)
                cursor.execute("SELECT code_verifier, credentials_json FROM oauth_states WHERE state = ?", (state,))
                row = cursor.fetchone()
                
                if not row:
                    _dbg("[OAUTH] DB에 state가 존재하지 않음 (이미 처리됨).")
                    st.query_params.clear()
                    break
                    
                code_verifier, saved_creds_json = row
                if code_verifier == 'None':
                    code_verifier = None
                    
                if saved_creds_json == 'PROCESSING':
                    _dbg("[OAUTH] 다른 스레드가 토큰 교환 중. 대기...")
                    time.sleep(0.5)
                    continue
                    
                if saved_creds_json:
                    # 다른 스레드(이전 실행)에서 이미 토큰 교환을 완료한 경우
                    _dbg("[OAUTH] 다른 스레드에서 이미 토큰 교환 완료. DB에서 가져옴.")
                    creds_json = saved_creds_json
                    break
                else:
                    # 내가 토큰 교환을 해야 하는 경우
                    _dbg("[OAUTH] 토큰 교환 권한 획득 (PROCESSING 마킹)")
                    cursor.execute("UPDATE oauth_states SET credentials_json = 'PROCESSING' WHERE state = ?", (state,))
                    conn.commit()
                    
                    # 현재 접속 프로토콜 및 호스트 기반으로 Redirect URI 결정
                    host = st.context.headers.get("host", "localhost:8501")
                    if "duckdns.org" in host:
                        proto = "https"
                    else:
                        proto = st.context.headers.get("x-forwarded-proto", "http")
                        
                    redirect_uri = f"{proto}://{host}"
                    flow = get_oauth_flow(redirect_uri=redirect_uri)
                    
                    if flow:
                        try:
                            flow.fetch_token(code=current_code, code_verifier=code_verifier)
                            creds_json = flow.credentials.to_json()
                            
                            # 만약 내가 중간에 끊기더라도 다음 스레드가 쓸 수 있게 DB에 완료 저장
                            cursor.execute("UPDATE oauth_states SET credentials_json = ? WHERE state = ?", (creds_json, state))
                            conn.commit()
                            _dbg("[OAUTH] 토큰 교환 성공 및 DB 저장 완료.")
                        except Exception as e:
                            _dbg(f"[DEBUG] 인증 예외 발생: {e}")
                            st.query_params.clear()
                            # 에러 시 레코드 삭제
                            cursor.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
                            conn.commit()
                    break
                    
            if creds_json:
                # 세션 ID 생성 및 DB 저장
                new_session_id = str(uuid.uuid4())
                cursor.execute("INSERT INTO sessions (session_id, credentials_json) VALUES (?, ?)", (new_session_id, creds_json))
                conn.commit()
                
                # 사용한 state 정리는 생략 (다른 스레드가 읽을 수 있도록 유지, DB 용량 이슈는 거의 없음)
                
                # 세션에 저장 (query_params를 건드리지 않으므로 세션 유지됨)
                st.session_state['user_credentials'] = creds_json
                st.session_state['pending_session_id'] = new_session_id
                
                if 'code_verifier' in st.session_state:
                    del st.session_state['code_verifier']
                
                _dbg(f"[DEBUG] 최종 인증 처리 완료! session_id={new_session_id}")
                
            conn.close()
    elif has_code and has_creds:
        # 이미 로그인된 상태에서 OAuth 파라미터가 남아있으면 정리
        st.query_params.clear()
    # ============================================================
    _t = _time.time()
    youtube = get_youtube_client()
    is_logged_in = youtube is not None
    _dbg(f"[PERF] get_youtube_client: {_time.time()-_t:.3f}s")
    user_info = None
    user_id = None
    
    if is_logged_in:
        # 방금 로그인 완료된 경우 쿠키에 세션ID 저장 (영구 로그인)
        pending_sid = st.session_state.pop('pending_session_id', None)
        if pending_sid:
            expires_at = datetime.now() + timedelta(days=30)
            cookie_manager.set('login_session_id', pending_sid, expires_at=expires_at)
        
        # URL에 OAuth 파라미터가 남아있으면 JS로 정리 (세션 리셋 방지)
        if 'code' in query_params:
            components.html("""
                <script>
                    window.parent.history.replaceState({}, '', window.parent.location.pathname);
                </script>
            """, height=0)
        
        # 세션에 캐싱된 사용자 정보 사용 (API 쿠타 절약)
        if 'user_info' not in st.session_state:
            user_info = get_current_user_info(youtube)
            if user_info:
                st.session_state['user_info'] = user_info
        else:
            user_info = st.session_state['user_info']
        
        if user_info:
            user_id = user_info['user_id']
            if 'viewed_insights' not in st.session_state:
                try:
                    st.session_state['viewed_insights'] = get_read_insight_ids(user_id)
                except Exception as e:
                    print(f"[DB ERROR] 읽은 분석 목록 로드 실패: {e}")
                    st.session_state['viewed_insights'] = set()
    
    # ============================================================
    # 🔒 보안 게이트: 구글 로그인 없으면 클로킹 페이지로 차단
    # ============================================================
    if not is_logged_in:
        st.markdown("""
        <style>
            [data-testid="stSidebar"] { display: none !important; }
            .block-container { max-width: 600px !important; margin: auto; }
        </style>
        """, unsafe_allow_html=True)
        
        st.markdown("<br><br>", unsafe_allow_html=True)
        st.markdown("""
        <div style="text-align: center;">
            <h1 style="font-size: 3.5rem; margin-bottom: 0;">🔍</h1>
            <h1 style="margin-top: 0;">Insight Pipeline</h1>
            <p style="color: #888; font-size: 1.1rem; margin-bottom: 2rem;">
                YouTube 영상을 심층 분석하고, 나만의 인터넷 신문을 발행하세요.
            </p>
            <hr style="border: none; border-top: 1px solid #333; margin: 2rem 0;">
        </div>
        """, unsafe_allow_html=True)
        
        # 구글 로그인 버튼
        if CLIENT_SECRET_PATH.exists():
            # 현재 접속 프로토콜 및 호스트 기반으로 Redirect URI 결정
            host = st.context.headers.get("host", "localhost:8501")
            if "duckdns.org" in host:
                proto = "https"
            else:
                proto = st.context.headers.get("x-forwarded-proto", "http")
                
            redirect_uri = f"{proto}://{host}"
            
            flow = get_oauth_flow(redirect_uri=redirect_uri)
            if flow:
                auth_url, state = flow.authorization_url(prompt='consent')
                
                # PKCE 검증을 위한 code_verifier 저장 (세션 + DB 이중 백업)
                st.session_state['code_verifier'] = flow.code_verifier
                try:
                    conn = sqlite3.connect(DB_PATH)
                    cursor = conn.cursor()
                    # 1시간 이상 된 오래된 상태값 정리
                    cursor.execute("DELETE FROM oauth_states WHERE created_at < datetime('now', '-1 hour')")
                    
                    # flow.code_verifier가 None일 경우 'None' 문자열로 저장하여 DB NOT NULL 제약조건 통과
                    cv_to_save = flow.code_verifier if flow.code_verifier else 'None'
                    cursor.execute("INSERT INTO oauth_states (state, code_verifier) VALUES (?, ?)", 
                                 (state, cv_to_save))
                    conn.commit()
                    conn.close()
                except Exception as e:
                    print(f"[ERROR] OAuth 상태 저장 실패: {e}")
                
                st.markdown(f"""
                <div style="text-align: center; margin-top: 1rem;">
                    <a href="{auth_url}" target="_self" style="
                        display: inline-block;
                        padding: 14px 40px;
                        background: linear-gradient(135deg, #4285F4, #34A853);
                        color: white;
                        text-decoration: none;
                        border-radius: 8px;
                        font-size: 1.1rem;
                        font-weight: 600;
                        box-shadow: 0 4px 15px rgba(66, 133, 244, 0.3);
                        transition: transform 0.2s;
                    ">🔐 Google 계정으로 로그인</a>
                </div>
                """, unsafe_allow_html=True)
        else:
            st.error("⚠️ client_secret.json 파일이 없습니다. 관리자에게 문의하세요.")
        
        st.markdown("""
        <div style="text-align: center; margin-top: 3rem; color: #666; font-size: 0.85rem;">
            <p>이 서비스는 허가된 사용자만 이용할 수 있습니다.</p>
        </div>
        """, unsafe_allow_html=True)
        
        st.stop()  # 🚫 여기서 앱 완전 정지 — 아래 코드는 절대 실행되지 않음
    
    # ============================================================
    # 사이드바 (로그인 성공 시에만 도달)
    # ============================================================
    with st.sidebar:
        # 🎨 사이드바 스타일 커스텀 (글씨 크기 및 간격)
        st.markdown("""
            <style>
                /* 사이드바 모든 버튼의 글자 크기 및 높이 조절 */
                [data-testid="stSidebar"] .stButton button p {
                    font-size: 13px !important;  /* ← 여기서 글씨 크기 조절 */
                }
                [data-testid="stSidebar"] .stButton button {
                    height: 2.2rem !important;  /* 버튼 높이 조절 */
                    padding: 0px 10px !important;
                }
                /* 사이드바 제목(Header) 크기 조절 */
                [data-testid="stSidebar"] h2 {
                    font-size: 1.1rem !important;
                    font-weight: 700 !important;
                    padding-bottom: 5px !important;
                }
                /* 프로필 텍스트 크기 */
                [data-testid="stSidebar"] .stMarkdown p {
                    font-size: 14px;
                }
            </style>
        """, unsafe_allow_html=True)

        # 홈 버튼
        if st.button("🏠 홈", key="home_btn", use_container_width=True):
            st.session_state.pop('selected_insight_id', None)
            st.rerun()

        # 로그인 상태 프로필 표시
        col_profile, col_logout = st.columns([3, 1])
        with col_profile:
            st.markdown(f"👤 **{user_info['name']}**")
        with col_logout:
            if st.button("🚨", key="logout_btn", help="로그아웃"):
                # 쿠키와 연동된 DB 세션 삭제
                session_id = cookie_manager.get('login_session_id')
                if session_id:
                    conn = sqlite3.connect(DB_PATH)
                    cursor = conn.cursor()
                    cursor.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
                    conn.commit()
                    conn.close()
                    cookie_manager.delete('login_session_id')
                
                # 세션 초기화
                for key in ['user_credentials', 'user_info', 'subscription_videos']:
                    st.session_state.pop(key, None)
                st.rerun()
        
        st.markdown("---")
        
        st.header("⚙️ 설정")
        
        api_key = st.text_input(
            "🔑 Google API Key",
            type="password",
            value=st.session_state.get('api_key', default_api_key),
            placeholder="AIza...",
            help="Google AI Studio에서 발급받은 API Key를 입력하세요. (config.json에서 자동 로드 가능)"
        )
        
        if api_key:
            st.session_state['api_key'] = api_key
            st.success("✅ Google API Key 설정됨")
        
        # Qwen (DashScope) API 키 입력
        qwen_api_key = st.text_input(
            "🔑 Qwen API Key (선택)",
            type="password",
            value=st.session_state.get('qwen_api_key', default_qwen_api_key),
            placeholder="sk-...",
            help="Alibaba Cloud DashScope에서 발급받은 API Key. Qwen 모델 사용 시 필요합니다."
        )
        
        if qwen_api_key:
            st.session_state['qwen_api_key'] = qwen_api_key
            st.success("✅ Qwen API Key 설정됨")
        else:
            st.session_state['qwen_api_key'] = ''
        
        with st.expander("📋 주요 인물 팩트시트", expanded=False):
            st.caption("요약 시 LLM이 참고하는 인물 정보입니다. 인사 변경 시 수정하세요.")
            current_factsheet = _load_factsheet()
            edited_factsheet = st.text_area(
                "팩트시트 내용",
                value=current_factsheet,
                height=150,
                key="factsheet_editor",
                label_visibility="collapsed"
            )
            if st.button("💾 저장", key="save_factsheet_btn", use_container_width=True):
                _save_factsheet(edited_factsheet)
                st.success("✅ 팩트시트 저장 완료")
                st.rerun()
        
        st.markdown("---")
        
        # 현재 메뉴 상태에 따라 사이드바 콘텐츠 분기
        current_menu = st.session_state.get('current_menu', '')
        
        if current_menu == "💬 RAG 챗봇" and is_logged_in and user_id:
            # RAG 챗봇 탭 선택 시: RAG 세션 목록만 표시
            st.header("💬 대화 세션")
            if st.button("➕ 새 대화 시작", use_container_width=True, key="sidebar_new_session"):
                st.session_state.current_rag_session_id = None
                st.session_state.rag_messages = []
                st.rerun()
                
            sessions = get_rag_sessions(user_id)
            if sessions:
                for s in sessions:
                    col_title, col_del = st.columns([8, 2])
                    with col_title:
                        is_active = (st.session_state.get('current_rag_session_id') == s['id'])
                        title_display = f"💬 {s['title']}" if is_active else s['title']
                        if st.button(title_display, key=f"sb_session_{s['id']}", use_container_width=True):
                            st.session_state.current_rag_session_id = s['id']
                            st.session_state.rag_messages = get_rag_history(user_id, limit=50, session_id=s['id'])
                            st.rerun()
                    with col_del:
                        if st.button("🗑️", key=f"sb_sdel_{s['id']}", help="세션 삭제"):
                            delete_rag_session(s['id'])
                            if st.session_state.get('current_rag_session_id') == s['id']:
                                st.session_state.current_rag_session_id = None
                                st.session_state.rag_messages = []
                            st.rerun()
            else:
                st.caption("아직 대화 기록이 없습니다.")
        else:
            # 기타 탭 선택 시: 기존 유튜브 분석 목록 표시
        
            # 저장된 분석 목록 (로그인 시만 표시)
            if is_logged_in and user_id:
                col_header, col_readall, col_refresh = st.columns([5, 1, 1])
                with col_header:
                    st.header("📚 저장된 분석")
                with col_readall:
                    st.markdown("<br>", unsafe_allow_html=True)
                    if st.button("✅", key="mark_all_read", help="모두 읽음 처리"):
                        try:
                            conn = sqlite3.connect(DB_PATH)
                            cursor = conn.cursor()
                            cursor.execute("""
                                INSERT OR IGNORE INTO read_insights (user_id, insight_id)
                                SELECT ?, id FROM insights WHERE user_id = ?
                            """, (user_id, user_id))
                            conn.commit()
                            conn.close()
                            st.session_state['viewed_insights'] = get_read_insight_ids(user_id)
                            st.toast("✅ 모든 분석을 읽음 처리했습니다.")
                        except Exception as e:
                            print(f"[DB ERROR] 모두 읽음 처리 실패: {e}")
                            st.toast("❌ 읽음 처리 중 오류가 발생했습니다.")
                        st.rerun()
                with col_refresh:
                    st.markdown("<br>", unsafe_allow_html=True)
                    if st.button("🔄", key="refresh_insights", help="분석 목록 새로고침"):
                        st.rerun()
                
                _t = _time.time()
                insights = get_all_insights(user_id=user_id)
                _dbg(f"[PERF] get_all_insights ({len(insights)} rows): {_time.time()-_t:.3f}s")
                
                if insights:
                    today_insights = []
                    week_insights = []
                    past_insights = []
                    
                    now = datetime.utcnow()
                    
                    for insight in insights:
                        created_at_str = insight['created_at']
                        try:
                            created_dt = datetime.strptime(created_at_str[:19], '%Y-%m-%d %H:%M:%S')
                        except Exception:
                            created_dt = now
                            
                        diff = now - created_dt
                        
                        if diff.total_seconds() <= 24 * 3600:
                            today_insights.append(insight)
                        elif diff.total_seconds() <= 168 * 3600:
                            week_insights.append(insight)
                        else:
                            past_insights.append(insight)
                            
                    def render_insight_list(insight_list, prefix=""):
                        for insight in insight_list:
                            col1, col2 = st.columns([5, 1])
                            with col1:
                                title = insight['title'] if insight['title'] else f"영상 {insight['video_id'][:8]}..."
                                viewed = st.session_state.get('viewed_insights', set())
                                is_viewed = insight['id'] in viewed
                                is_current = st.session_state.get('selected_insight_id') == insight['id']
                                
                                if is_current:
                                    icon = "👉"
                                elif is_viewed:
                                    icon = "✅"
                                else:
                                    icon = "💾"
                                btn_label = f"{icon} {title}"
                                if st.button(btn_label[:30] + ("..." if len(btn_label) > 30 else ""), key=f"{prefix}view_{insight['id']}", use_container_width=True):
                                    st.session_state['selected_insight_id'] = insight['id']
                                    if 'viewed_insights' not in st.session_state:
                                        st.session_state['viewed_insights'] = set()
                                    st.session_state['viewed_insights'].add(insight['id'])
                                    try:
                                        mark_insight_as_read(user_id, insight['id'])
                                    except Exception as e:
                                        print(f"[DB ERROR] 읽음 처리 기록 실패: {e}")
                                    st.rerun()
                            with col2:
                                if st.button("🗑️", key=f"{prefix}del_{insight['id']}"):
                                    delete_insight(insight['id'])
                                    st.rerun()

                    if today_insights:
                        st.markdown(f"**🔹 오늘 분석** ({len(today_insights)}개)")
                        render_insight_list(today_insights, prefix="today_")
                        
                    if week_insights:
                        WEEK_PAGE_SIZE = 20
                        week_total_pages = (len(week_insights) + WEEK_PAGE_SIZE - 1) // WEEK_PAGE_SIZE
                        
                        if 'week_page' not in st.session_state:
                            st.session_state['week_page'] = 0
                        week_current_page = st.session_state['week_page']
                        week_current_page = max(0, min(week_current_page, week_total_pages - 1))
                        
                        week_start = week_current_page * WEEK_PAGE_SIZE
                        week_end = min(week_start + WEEK_PAGE_SIZE, len(week_insights))
                        week_page_items = week_insights[week_start:week_end]
                        
                        with st.expander(f"**🔸 금주 분석** ({len(week_insights)}개)"):
                            if week_total_pages > 1:
                                wn1, wn2, wn3 = st.columns([1, 2, 1])
                                with wn1:
                                    if st.button("◀ 이전", key="week_prev", disabled=(week_current_page == 0), use_container_width=True):
                                        st.session_state['week_page'] = week_current_page - 1
                                        st.rerun()
                                with wn2:
                                    st.markdown(f"<div style='text-align:center; padding:5px;'>{week_current_page + 1} / {week_total_pages} 페이지</div>", unsafe_allow_html=True)
                                with wn3:
                                    if st.button("다음 ▶", key="week_next", disabled=(week_current_page >= week_total_pages - 1), use_container_width=True):
                                        st.session_state['week_page'] = week_current_page + 1
                                        st.rerun()
                            render_insight_list(week_page_items, prefix="week_")
                            
                    if past_insights:
                        PAGE_SIZE = 20
                        total_pages = (len(past_insights) + PAGE_SIZE - 1) // PAGE_SIZE
                        
                        if 'past_page' not in st.session_state:
                            st.session_state['past_page'] = 0
                        current_page = st.session_state['past_page']
                        current_page = max(0, min(current_page, total_pages - 1))
                        
                        start_idx = current_page * PAGE_SIZE
                        end_idx = min(start_idx + PAGE_SIZE, len(past_insights))
                        page_items = past_insights[start_idx:end_idx]
                        
                        with st.expander(f"**📂 과거 분석** ({len(past_insights)}개)", expanded=False):
                            _t = _time.time()
                            
                            # 페이지 네비게이션 (상단)
                            if total_pages > 1:
                                nav_col1, nav_col2, nav_col3 = st.columns([1, 2, 1])
                                with nav_col1:
                                    if st.button("◀ 이전", key="past_prev", disabled=(current_page == 0), use_container_width=True):
                                        st.session_state['past_page'] = current_page - 1
                                        st.rerun()
                                with nav_col2:
                                    st.markdown(f"<div style='text-align:center; padding:5px;'>{current_page + 1} / {total_pages} 페이지</div>", unsafe_allow_html=True)
                                with nav_col3:
                                    if st.button("다음 ▶", key="past_next", disabled=(current_page >= total_pages - 1), use_container_width=True):
                                        st.session_state['past_page'] = current_page + 1
                                        st.rerun()
                            
                            render_insight_list(page_items, prefix="past_")
                            _dbg(f"[PERF] render past_insights ({len(page_items)}/{len(past_insights)} items, page {current_page+1}/{total_pages}): {_time.time()-_t:.3f}s")
                else:
                    st.caption("저장된 분석이 없습니다.")
        
        st.markdown("---")
        st.caption("Powered by Google Gemini 2.5 Flash")
    
    
    # ============================================================
    # 메인 화면
    # ============================================================
    _dbg(f"[PERF] sidebar 완료: {_time.time()-_perf_start:.3f}s")
    st.title("🔍 Insight Pipeline")
    st.markdown("*YouTube 영상을 심층 분석하여 핵심 지식을 추출합니다.*")
    
    # 저장된 분석 보기 모드
    if 'selected_insight_id' in st.session_state:
        selected_id = st.session_state['selected_insight_id']
        # 좌측 메뉴에서 선택 시 메인 화면이 최상단으로 보이도록 스크롤 조작
        # Streamlit은 HTML 문자열이 같으면 iframe을 새로고침하지 않으므로, id를 넣어 매번 다르게 인식시킵니다.
        components.html(
            f"""
            <script>
                var attempts = 0;
                var myparent = window.parent;
                var interval = setInterval(function() {{
                    myparent.scrollTo(0, 0);
                    var containers = myparent.document.querySelectorAll('.stAppViewContainer, .main, [data-testid="stAppViewMain"], [data-testid="stMain"]');
                    containers.forEach(function(c) {{
                        c.scrollTo(0, 0);
                        c.scrollTop = 0;
                    }});
                    attempts += 1;
                    if (attempts > 10) {{ clearInterval(interval); }}
                }}, 50); // 실행 ID: {selected_id}
            </script>
            """,
            height=0
        )
        
        _t = _time.time()
        insight = get_insight_by_id(selected_id)
        _dbg(f"[PERF] get_insight_by_id: {_time.time()-_t:.3f}s")
        
        if insight:
            title = insight['title'] if insight['title'] else "분석 결과"
            display_analysis = insight['analysis_result']
            
            # 저장된 analysis_result가 raw JSON이면 파싱하여 표시
            raw = display_analysis.strip()
            
            # 0. 앞뒤 마크다운 코드블록(```json) 제거
            if raw.startswith('```'):
                raw = re.sub(r'^```(json)?\s*', '', raw)
            if raw.endswith('```'):
                raw = re.sub(r'\s*```$', '', raw)
                
            if raw.startswith('{'):
                parsed_ok = False
                # 1차: json.loads 시도 (잘린 JSON 복구 포함)
                try:
                    fixed_raw = raw
                    if not fixed_raw.endswith('}'):
                        if fixed_raw.count('"') % 2 != 0:
                            fixed_raw += '"'
                        fixed_raw += '\n}'
                        
                    parsed = json.loads(fixed_raw, strict=False)
                    if isinstance(parsed, dict):
                        if 'analysis' in parsed:
                            display_analysis = parsed['analysis']
                            parsed_ok = True
                        if 'title' in parsed and title in ("분석 완료", "분석 결과", "제목 없음"):
                            title = parsed['title']
                except Exception:
                    pass
                
                # 2차: json.loads 실패 시 정규식으로 추출
                if not parsed_ok:
                    # "analysis": "..." 뒷부분 전체를 추출 (잘려서 닫는 따옴표가 없을 수 있음)
                    analysis_match = re.search(r'"analysis"\s*:\s*"(.*)', raw, re.DOTALL)
                    if analysis_match:
                        display_analysis = analysis_match.group(1).strip()
                        
                        # 단계별로 끝부분 쓰레기 문자 제거
                        if display_analysis.endswith('```'):
                            display_analysis = display_analysis[:-3].strip()
                        if display_analysis.endswith('}'):
                            display_analysis = display_analysis[:-1].strip()
                        if display_analysis.endswith('"'):
                            display_analysis = display_analysis[:-1].strip()
                            
                        # JSON 이스케이프 해제
                        display_analysis = display_analysis.replace('\\"', '"')
                    
                    if title in ("분석 완료", "분석 결과", "제목 없음"):
                        title_match = re.search(r'"title"\s*:\s*"([^"]*)"', raw)
                        if title_match:
                            title = title_match.group(1)
                
                # literal \n을 실제 줄바꿈으로 변환
                if '\\n' in display_analysis:
                    display_analysis = display_analysis.replace('\\n', '\n')
            
            # 상단: 제목 + 썸네일 (비율 조정: [2, 1] = 큰 썸네일, [3, 1] = 작은 썸네일)
            col_title, col_thumb = st.columns([2, 1])
            with col_title:
                st.subheader(f"📊 {title}")
                
                pub_at = insight['published_at']
                pub_info = f"업로드: {pub_at[:10]} | " if pub_at else ""
                model_info = f" | 모델: {insight['model_name']}" if 'model_name' in insight.keys() and insight['model_name'] else ""
                st.caption(f"Video ID: {insight['video_id']} | {pub_info}저장: {insight['created_at'][:19]}{model_info}")
                st.markdown(f"🔗 [YouTube 링크]({insight['video_url']})")
            with col_thumb:
                # YouTube 썸네일 자동 생성 (video_id로 URL 생성)
                thumbnail_url = f"https://img.youtube.com/vi/{insight['video_id']}/hqdefault.jpg"
                st.image(thumbnail_url, use_container_width=True)
            
            st.markdown("---")
            st.markdown(display_analysis)
            
            col1, col2, col3 = st.columns([2, 1, 1])
            with col1:
                st.download_button(
                    label="📄 Markdown으로 다운로드",
                    data=insight['analysis_result'],
                    file_name=f"insight_{insight['video_id']}.md",
                    mime="text/markdown"
                )
            with col2:
                if st.button("🔄 재분석", use_container_width=True):
                    st.session_state['show_reanalyze'] = not st.session_state.get('show_reanalyze', False)
            with col3:
                if st.button("🔙 돌아가기", use_container_width=True):
                    del st.session_state['selected_insight_id']
                    st.session_state.pop('show_reanalyze', None)
                    st.rerun()
            
            if st.session_state.get('show_reanalyze'):
                st.markdown("---")
                st.info("💡 모델을 변경하여 이 영상을 다시 분석하고 결과를 덮어씁니다.")
                _reanalyze_options = [
                    "Gemini 3.1 Flash Lite (신형 고효율)",
                    "Gemini 2.5 Flash Lite (초경량)",
                    "Gemini 2.5 Flash (고품질/긴 대본)"
                ]
                if st.session_state.get('qwen_api_key'):
                    _reanalyze_options.append("Qwen Flash (저비용, 고성능)")
                re_model_opt = st.selectbox(
                    "재분석 모델", 
                    _reanalyze_options, 
                    index=0,
                    key="reanalyze_model_select"
                )
                re_pipeline_mode = st.radio(
                    "분석 방식",
                    options=["자동 분석 (기본값)", "빠른 분석 (A안)", "심층 분석 (D안)"],
                    index=0,
                    horizontal=True,
                    help="• 자동 분석 (기본값): 자막 15,000자 이상 시 D안 심층 분석, 미만 시 A안 빠른 분석 자동 선택\n• 빠른 분석 (A안): 자막 길이와 관계없이 빠른 핵심 요약\n• 심층 분석 (D안): 팩트와 수치, 반대 관점을 정밀 보존하는 주제별 마스터 리포트",
                    key="reanalyze_pipeline_mode_select"
                )
                if st.button("🚀 선택한 모델로 다시 돌리기", type="primary"):
                    if "Qwen" in re_model_opt:
                        force_val = "qwen-flash"
                    elif "2.5 Flash Lite" in re_model_opt:
                        force_val = "gemini-2.5-flash-lite"
                    elif "2.5 Flash" in re_model_opt or "고품질" in re_model_opt:
                        force_val = "gemini-2.5-flash"
                    else:
                        force_val = "gemini-3.1-flash-lite"
                    api_key = st.session_state.get('api_key', '')
                    if not api_key and force_val not in QWEN_MODELS:
                        st.error("API Key가 설정되어 있지 않습니다.")
                    else:
                        with st.spinner("🤖 재분석 중... (완료 시 자동 새로고침)"):
                            try:
                                transcript = get_transcript(insight['video_id'])
                                new_title, new_cat, new_analysis, new_model_name = analyze_with_gemini(
                                    transcript, api_key, force_model=force_val,
                                    qwen_api_key=st.session_state.get('qwen_api_key', ''),
                                    pipeline_mode=re_pipeline_mode
                                )
                                
                                conn = sqlite3.connect(DB_PATH)
                                cursor = conn.cursor()
                                cursor.execute("UPDATE insights SET title = ?, category = ?, analysis_result = ?, model_name = ? WHERE id = ?", 
                                               (new_title, new_cat, new_analysis, new_model_name, selected_id))
                                conn.commit()
                                conn.close()
                                
                                st.session_state.pop('show_reanalyze', None)
                                st.rerun()
                            except Exception as e:
                                st.error(f"재분석 실패: {str(e)}")
            return
    
    # 주식 스케줄러 시작
    if is_logged_in:
        init_stock_scheduler()
    
    # 기존 탭(st.tabs)과 유사한 디자인을 유지하면서 최적화(Lazy Loading)를 달성하기 위해 가로형 라디오 버튼 사용
    if is_logged_in:
        menus = ["🔗 URL 분석", "📺 구독 피드", "📖 위키", "📈 주식 데이터", "📊 컨센서스 분석", "📰 내 신문", "📋 요약 데이터", "💬 RAG 챗봇"]
    else:
        menus = ["🔗 URL 분석"]
        
    selected_menu = st.radio("📌 메뉴 선택", menus, horizontal=True, label_visibility="collapsed")
    st.session_state['current_menu'] = selected_menu
    
    # ============================================================
    # 탭 1: URL 직접 입력 분석
    # ============================================================
    if selected_menu == "🔗 URL 분석":
        st.markdown("---")
        
        youtube_url = st.text_input(
            "📺 YouTube URL",
            placeholder="https://www.youtube.com/watch?v=...",
            label_visibility="collapsed"
        )
        
        # 분석 방식 선택 UI (자동 분석 기본값)
        selected_pipeline_mode = st.radio(
            "⚙️ 분석 방식 선택",
            options=["자동 분석 (기본값)", "빠른 분석 (A안)", "심층 분석 (D안)"],
            index=0,
            horizontal=True,
            help="• 자동 분석 (기본값): 자막 15,000자 이상 시 D안 심층 분석, 미만 시 A안 빠른 분석 자동 선택\n• 빠른 분석 (A안): 자막 길이와 관계없이 핵심 요약 리포트 생성\n• 심층 분석 (D안): 팩트와 수치, 반대 관점을 정밀 보존하는 주제별 마스터 리포트 생성",
            key="direct_url_pipeline_mode"
        )
        
        col_model, col_btn = st.columns([4, 1])
        with col_model:
            # Qwen API 키가 있으면 Qwen 옵션도 표시
            _model_options = [
                "자동 (길이 최적화: 3.1 Flash Lite / 2.5 Flash)",
                "Gemini 3.1 Flash Lite (신형 고효율, 권장)",
                "Gemini 2.5 Flash Lite (초경량)",
                "Gemini 2.5 Flash (고품질/긴 대본)"
            ]
            if st.session_state.get('qwen_api_key'):
                _model_options.append("Qwen Flash (저비용, 고성능)")
            selected_model_option = st.selectbox(
                "분석 모델 선택",
                options=_model_options,
                index=0,
                label_visibility="collapsed"
            )
        with col_btn:
            analyze_button = st.button("🚀 분석 시작", use_container_width=True)
        
        if analyze_button:
            if 'api_key' not in st.session_state or not st.session_state['api_key']:
                st.error("❌ 먼저 사이드바에서 Google API Key를 입력해주세요.")
                return
            
            if not youtube_url:
                st.error("❌ YouTube URL을 입력해주세요.")
                return
            
            video_id = extract_video_id(youtube_url)
            if not video_id:
                st.error("❌ 올바른 YouTube URL 형식이 아닙니다.")
                return
            
            try:
                with st.spinner("📥 자막 추출 중..."):
                    transcript = get_transcript(video_id)
                
                with st.expander("📝 추출된 자막 보기", expanded=False):
                    st.text_area(
                        "자막 원문",
                        value=transcript[:3000] + ("..." if len(transcript) > 3000 else ""),
                        height=200,
                        disabled=True
                    )
                
                with st.spinner("🤖 AI 분석 중..."):
                    force_model_val = None
                    if "Qwen" in selected_model_option:
                        force_model_val = "qwen-flash"
                    elif "3.1 Flash Lite" in selected_model_option:
                        force_model_val = "gemini-3.1-flash-lite"
                    elif "2.5 Flash Lite" in selected_model_option:
                        force_model_val = "gemini-2.5-flash-lite"
                    elif "2.5 Flash" in selected_model_option or "고품질" in selected_model_option:
                        force_model_val = "gemini-2.5-flash"
                        
                    video_meta = {"video_id": video_id}
                    title, category, analysis_result, model_name = analyze_with_gemini(
                        transcript, 
                        st.session_state['api_key'],
                        force_model=force_model_val,
                        qwen_api_key=st.session_state.get('qwen_api_key', ''),
                        pipeline_mode=selected_pipeline_mode,
                        video_meta=video_meta
                    )
                
                # 1. YouTube Data API로 정확한 채널명 및 게시일 가져오기 시도
                url_channel_title = None
                url_published_at = None
                try:
                    youtube = get_youtube_client()
                    if youtube:
                        vid_resp = youtube.videos().list(part="snippet", id=video_id).execute()
                        if vid_resp.get("items"):
                            snippet = vid_resp["items"][0]["snippet"]
                            url_channel_title = snippet.get("channelTitle")
                            url_published_at = snippet.get("publishedAt")
                except Exception as e:
                    print(f"[URL_ANALYSIS] YouTube API fetch failed: {e}")
                    
                # 2. API 실패 시 oEmbed API로 채널명이라도 가져오기 (Fallback)
                if not url_channel_title:
                    try:
                        oembed_resp = requests.get(
                            f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json",
                            timeout=5
                        )
                        if oembed_resp.status_code == 200:
                            url_channel_title = oembed_resp.json().get('author_name')
                    except Exception:
                        pass
                
                # 로그인 상태에서만 DB에 저장
                if is_logged_in and user_id:
                    db_id = save_insight(video_id, youtube_url, title, transcript, analysis_result, user_id=user_id, published_at=url_published_at, category=category, channel_title=url_channel_title, model_name=model_name)
                    if db_id:
                        try:
                            mark_insight_as_read(user_id, db_id)
                            if 'viewed_insights' in st.session_state:
                                st.session_state['viewed_insights'].add(db_id)
                        except Exception as e:
                            print(f"[DB ERROR] 분석 생성 시 읽음 처리 실패: {e}")
                    st.success(f"✅ '{title}' 저장 완료!")
                else:
                    st.info("💡 로그인하면 분석 결과가 자동 저장됩니다.")
                
                st.markdown("---")
                st.subheader(f"📊 {title}")
                st.caption(f"🏷️ 카테고리: {category}")
                
                # JSON이 raw로 반환된 경우 한 번 더 파싱 시도
                display_result = analysis_result
                if analysis_result.strip().startswith('{'):
                    try:
                        parsed = json.loads(analysis_result)
                        if 'analysis' in parsed:
                            display_result = parsed['analysis']
                    except:
                        pass
                
                st.markdown(display_result)
                
                st.download_button(
                    label="📄 Markdown으로 다운로드",
                    data=analysis_result,
                    file_name=f"insight_{video_id}.md",
                    mime="text/markdown"
                )
                
            except Exception as e:
                st.error(f"❌ 오류: {str(e)}")
    
    elif selected_menu == "📺 구독 피드":
        st.markdown("---")
        
        # 조회 기간 선택
        col_period, _ = st.columns([1, 4])
        with col_period:
            days_map = {"3일": 3, "7일": 7, "14일": 14, "30일": 30}
            
            selected_label = st.selectbox(
                "📅 조회 기간",
                options=list(days_map.keys()),
                index=1,
                key="days_selector"
            )
            selected_days = days_map[selected_label]
        
        # 로그인 완료 - 구독 채널 영상 표시
        st.success("✅ YouTube 연결됨")
        
        if st.button("🔄 새로고침"):
            if 'subscription_videos' in st.session_state:
                del st.session_state['subscription_videos']
            st.rerun()
        
        # 구독 채널 영상 캐싱 (항상 30일치 가져와서 표시 시 필터링)
        MAX_FETCH_DAYS = 30
        if 'subscription_videos' not in st.session_state:
            with st.spinner("📡 구독 채널 영상을 불러오는 중... (처음에는 시간이 걸릴 수 있습니다)"):
                try:
                    subscriptions = get_subscriptions(youtube)
                    all_videos = []
                    
                    progress_bar = st.progress(0)
                    for i, sub in enumerate(subscriptions):
                        videos = get_recent_videos(youtube, sub['channel_id'], days=MAX_FETCH_DAYS)
                        all_videos.extend(videos)
                        progress_bar.progress((i + 1) / len(subscriptions))
                    
                    progress_bar.empty()
                    
                    # 날짜순 정렬
                    all_videos.sort(key=lambda x: x['published_at'], reverse=True)
                    st.session_state['subscription_videos'] = all_videos
                    
                except Exception as e:
                    error_msg = str(e)
                    if 'quotaExceeded' in error_msg or 'quota' in error_msg.lower():
                        st.error("❌ API 할당량이 소진되었습니다. 내일 다시 시도해주세요.")
                    else:
                        st.error(f"❌ 오류: {error_msg}")
                    st.session_state.pop('subscription_videos', None)
        
        # 영상 그리드 표시 (선택한 기간으로 필터링)
        if 'subscription_videos' in st.session_state:
            all_cached_videos = st.session_state['subscription_videos']
            
            # 선택한 기간에 맞게 필터링
            cutoff = datetime.utcnow() - timedelta(days=selected_days)
            hidden_ids = get_hidden_video_ids(user_id=user_id)
            videos = [
                v for v in all_cached_videos
                if datetime.fromisoformat(v['published_at'].replace('Z', '+00:00')).replace(tzinfo=None) >= cutoff
                and v['video_id'] not in hidden_ids
            ]
            
            if not videos:
                st.info(f"📭 최근 {selected_days}일 내 업로드된 영상이 없습니다.")
            else:
                # 진행 중인 분석 상태 표시
                active_count = get_active_analysis_count()
                col_info, col_auto = st.columns([3, 1])
                with col_info:
                    status_text = f"**최근 {selected_days}일 영상: {len(videos)}개**"
                    if active_count > 0:
                        status_text += f" &nbsp;|&nbsp; ⏳ 분석 진행 중: {active_count}개"
                    st.markdown(status_text, unsafe_allow_html=True)
                with col_auto:
                    if active_count > 0:
                        if st.button("🔄 상태 갱신", key="refresh_status"):
                            st.rerun()
                
                # 분석 방식 선택 UI (자동 분석 기본값)
                st.radio(
                    "⚙️ 분석 방식 선택",
                    options=["자동 분석 (기본값)", "빠른 분석 (A안)", "심층 분석 (D안)"],
                    index=0,
                    horizontal=True,
                    help="• 자동 분석 (기본값): 자막 15,000자 이상 시 D안 심층 분석, 미만 시 A안 빠른 분석 자동 선택\n• 빠른 분석 (A안): 자막 길이와 관계없이 핵심 요약 리포트 생성\n• 심층 분석 (D안): 팩트와 수치, 반대 관점을 정밀 보존하는 주제별 마스터 리포트 생성",
                    key="global_new_video_pipeline_mode"
                )
                
                # 3열 그리드
                cols = st.columns(3)
                
                for i, video in enumerate(videos):
                    with cols[i % 3]:
                        render_video_card(video, user_id)
    
    elif selected_menu == "📈 주식 데이터":
        st.markdown("---")
        
        # 종목 추가 영역
        st.subheader("➕ 종목 추가")
        
        daily_groups = render_group_management(user_id, 'DAILY', 'daily')
        
        group_options = {"미지정 (기본)": None}
        for g in daily_groups: group_options[g['name']] = g['id']
        selected_daily_group_name = st.selectbox("추가할 그룹 선택", list(group_options.keys()), key="sel_g_daily")
        sel_g_daily_id = group_options[selected_daily_group_name]
        
        search_query = st.text_input(

            "종목 검색",
            placeholder="종목명 또는 종목코드 입력 (예: 삼성전자, 005930)",
            label_visibility="collapsed",
            key="stock_search_input"
        )
        
        if search_query and len(search_query.strip()) >= 1:
            query = search_query.strip()
            
            # 6자리 숫자 직접 입력 시 바로 추가 가능
            if re.match(r'^\d{6}$', query):
                col_direct, col_btn = st.columns([4, 1])
                with col_direct:
                    st.info(f"🔢 종목코드 직접 입력: **{query}**")
                with col_btn:
                    if st.button("➕ 추가", key="add_direct_btn", use_container_width=True):
                        with st.spinner(f"🔍 {query} 종목 정보 확인 중..."):
                            name = fetch_naver_stock_name(query)
                            if name:
                                get_or_create_stock(query, name, user_id=user_id, group_id=sel_g_daily_id)
                                st.success(f"✅ {name} ({query}) 등록 완료!")
                                st.rerun()
                            else:
                                st.error(f"❌ 종목코드 {query}을 찾을 수 없습니다.")
            
            # 종목명 검색
            results = search_stocks(query)
            
            if results:
                for r in results:
                    col_info, col_add = st.columns([4, 1])
                    with col_info:
                        market_badge = "🟦 코스피" if "유가증권" in r['market'] else "🟩 코스닥"
                        st.markdown(f"**{r['name']}** ({r['symbol']}) {market_badge}")
                    with col_add:
                        if st.button("➕", key=f"add_{r['symbol']}", use_container_width=True):
                            get_or_create_stock(r['symbol'], r['name'], user_id=user_id, group_id=sel_g_daily_id)
                            st.success(f"✅ {r['name']} ({r['symbol']}) 등록 완료!")
                            st.rerun()
            elif not re.match(r'^\d{6}$', query):
                st.caption("🔍 검색 결과가 없습니다.")
        
        st.markdown("---")
        
        # 관심 종목 목록
        st.subheader("📋 관심 종목 목록")
        watched = get_watched_stocks(user_id=user_id)
        
        if not watched:
            st.info("📭 등록된 종목이 없습니다. 위에서 종목코드를 추가해주세요.")
        else:
            # 스케줄러 상태
            if _stock_scheduler and _stock_scheduler.running:
                next_run = _stock_scheduler.get_job('stock_daily_fetch')
                if next_run and next_run.next_run_time:
                    st.caption(f"⏰ 다음 자동 수집: {next_run.next_run_time.strftime('%Y-%m-%d %H:%M')} (평일 18:00)")
            
            # 전체 수동 수집 버튼
            if st.button("📥 전체 수동 수집", key="fetch_all_stocks", help="모든 관심 종목 데이터를 한번에 수집합니다"):
                progress_bar = st.progress(0, text="전체 수집 준비 중...")
                success_count = 0
                fail_count = 0
                for idx, stock in enumerate(watched):
                    progress_bar.progress(
                        (idx) / len(watched),
                        text=f"📥 {stock['name']} ({idx+1}/{len(watched)}) 수집 중..."
                    )
                    try:
                        name, records = fetch_stock_data(stock['symbol'], pages=25)
                        if records:
                            save_daily_prices_bulk(stock['id'], records)
                            success_count += 1
                        else:
                            fail_count += 1
                    except Exception:
                        fail_count += 1
                progress_bar.progress(1.0, text="✅ 전체 수집 완료!")
                result_msg = f"✅ 전체 수집 완료: 성공 {success_count}개"
                if fail_count > 0:
                    result_msg += f", 실패 {fail_count}개"
                st.toast(result_msg, icon="📈")
                st.rerun()
            
            
            def render_daily_stock(stock):
                col_name, col_info, col_fetch, col_del = st.columns([3, 2, 1, 1])
                with col_name:
                    st.markdown(f"**{stock['name']}** (`{stock['symbol']}`)")
                with col_info:
                    last_date = stock['last_date'] or '-'
                    data_count = stock['data_count'] or 0
                    st.caption(f"최근: {last_date} | {data_count}건")
                with col_fetch:
                    if st.button("📥", key=f"fetch_{stock['id']}", help="수동 수집"):
                        with st.spinner(f"📥 {stock['name']} 데이터 수집 중..."):
                            name, records = fetch_stock_data(stock['symbol'], pages=25)
                            if records:
                                inserted = save_daily_prices_bulk(stock['id'], records)
                                st.toast(f"✅ {stock['name']}: {len(records)}건 수집 완료!", icon="📈")
                            else:
                                st.toast(f"⚠️ {stock['name']}: 수집된 데이터가 없습니다.", icon="⚠️")
                        st.rerun()
                with col_del:
                    if st.button("🗑️", key=f"del_stock_{stock['id']}", help="종목 삭제"):
                        delete_stock(stock['id'])
                        st.toast(f"🗑️ {stock['name']} 삭제 완료", icon="🗑️")
                        st.rerun()
            
            render_watched_stocks_grouped(watched, render_daily_stock, 'daily_list')
        st.markdown("---")
        
        # 데이터 조회 영역
        st.subheader("📊 데이터 조회")
        
        if watched:
            stock_options = {f"{s['name']} ({s['symbol']})": s for s in watched}
            selected_stock_label = st.selectbox(
                "종목 선택",
                options=list(stock_options.keys()),
                key="stock_viewer_select"
            )
            
            if selected_stock_label:
                selected_stock = stock_options[selected_stock_label]
                
                col_limit, col_download = st.columns([1, 4])
                with col_limit:
                    show_count = st.selectbox("조회 수", [50, 100, 200, 9999], index=0, key="price_limit",
                                               format_func=lambda x: "전체" if x == 9999 else str(x))
                
                prices = get_daily_prices(selected_stock['id'], limit=show_count)
                
                if prices:
                    # 테이블 데이터 구성
                    table_data = []
                    for p in prices:
                        mc = p['market_cap']
                        mc_str = f"{mc:,.0f}" if mc else "-"
                        table_data.append({
                            "날짜": p['date'],
                            "시가": f"{p['open_price']:,.0f}",
                            "고가": f"{p['high_price']:,.0f}",
                            "저가": f"{p['low_price']:,.0f}",
                            "종가": f"{p['close_price']:,.0f}",
                            "거래량": f"{p['volume']:,}",
                            "시가총액": mc_str
                        })
                    
                    st.dataframe(table_data, use_container_width=True, hide_index=True)
                    
                    # CSV 다운로드
                    csv_lines = ["날짜,시가,고가,저가,종가,거래량,시가총액"]
                    for p in prices:
                        mc = p['market_cap'] if p['market_cap'] else ''
                        csv_lines.append(f"{p['date']},{p['open_price']},{p['high_price']},{p['low_price']},{p['close_price']},{p['volume']},{mc}")
                    csv_content = "\n".join(csv_lines)
                    
                    with col_download:
                        st.markdown("<br>", unsafe_allow_html=True)
                        st.download_button(
                            label="📄 CSV 다운로드",
                            data=csv_content,
                            file_name=f"{selected_stock['symbol']}_prices.csv",
                            mime="text/csv",
                            key="csv_download"
                        )
                else:
                    st.info("📭 저장된 시세 데이터가 없습니다. 📥 버튼으로 데이터를 수집해주세요.")
        else:
            st.info("📭 종목을 먼저 추가해주세요.")
            
    elif selected_menu == "📊 컨센서스 분석":
        st.markdown("---")
        st.header("📊 컨센서스 영업이익 분석")
        st.markdown("관심 종목의 영업이익 컨센서스를 한눈에 비교합니다.")
        
        # 종목 추가 섹션 (컨센서스 전용)
        st.subheader("🔍 종목 추가 (컨센서스용)")
        
        cons_groups = render_group_management(user_id, 'CONSENSUS', 'cons')
        
        c_group_options = {"미지정 (기본)": None}
        for g in cons_groups: c_group_options[g['name']] = g['id']
        selected_cons_group_name = st.selectbox("추가할 그룹 선택", list(c_group_options.keys()), key="sel_g_cons")
        sel_g_cons_id = c_group_options[selected_cons_group_name]
        
        query = st.text_input("종목명 또는 종목코드 6자리 입력", placeholder="예: 삼성전자, 005930", key="consensus_search_input")

        
        if query:
            if re.match(r'^\d{6}$', query):
                col_direct, col_btn = st.columns([4, 1])
                with col_direct:
                    st.info(f"🔢 종목코드 직접 입력: **{query}**")
                with col_btn:
                    if st.button("➕ 추가", key="add_consensus_direct", use_container_width=True):
                        with st.spinner(f"🔍 {query} 종목 정보 확인 중..."):
                            name = fetch_naver_stock_name(query)
                            if name:
                                get_or_create_stock(query, name, user_id=user_id, stock_type='CONSENSUS', group_id=sel_g_cons_id)
                                st.success(f"✅ {name} ({query}) 등록 완료!")
                                st.rerun()
                            else:
                                st.error(f"❌ 종목코드 {query}을 찾을 수 없습니다.")
            
            # 종목명 검색
            results = search_stocks(query)
            if results:
                for r in results:
                    col_info, col_add = st.columns([4, 1])
                    with col_info:
                        market_badge = "🟦 코스피" if "유가증권" in r['market'] else "🟩 코스닥"
                        st.markdown(f"**{r['name']}** ({r['symbol']}) {market_badge}")
                    with col_add:
                        if st.button("➕", key=f"add_consensus_{r['symbol']}", use_container_width=True):
                            get_or_create_stock(r['symbol'], r['name'], user_id=user_id, stock_type='CONSENSUS', group_id=sel_g_cons_id)
                            st.success(f"✅ {r['name']} ({r['symbol']}) 등록 완료!")
                            st.rerun()
            elif not re.match(r'^\d{6}$', query):
                st.caption("🔍 검색 결과가 없습니다.")
        
        st.markdown("---")
        
        st.subheader("📋 컨센서스 관심 종목")
        st.caption("네이버 금융 WiseReport 기반 · 단위: 억원 · (E) = 추정치")
        
        watched_for_consensus = get_watched_stocks(user_id=user_id, stock_type='CONSENSUS')
        
        if not watched_for_consensus:
            st.info("📭 관심 종목을 등록하면 데이터를 수집할 수 있습니다.")
        else:
            col_fetch_all, col_spacer = st.columns([1, 3])
            with col_fetch_all:
                fetch_consensus_btn = st.button(
                    "📥 전체 수집 및 갱신",
                    key="fetch_all_consensus",
                    help="등록된 모든 종목의 컨센서스 데이터를 가져옵니다",
                    use_container_width=True
                )
            
            if fetch_consensus_btn:
                import time as _time
                progress = st.progress(0, text="데이터 수집 준비 중...")
                success_cnt = 0
                fail_cnt = 0
                
                for idx, stock in enumerate(watched_for_consensus):
                    progress.progress(
                        idx / len(watched_for_consensus),
                        text=f"📥 {stock['name']} ({idx+1}/{len(watched_for_consensus)}) 수집 중..."
                    )
                    try:
                        result = fetch_consensus_data(stock['symbol'])
                        if result and result['records']:
                            save_consensus_data(stock['id'], result['records'])
                            success_cnt += 1
                        else:
                            fail_cnt += 1
                    except Exception:
                        fail_cnt += 1
                    _time.sleep(1)
                
                progress.progress(1.0, text="✅ 수집 완료!")
                msg = f"✅ 수집 완료: 성공 {success_cnt}개"
                if fail_cnt > 0:
                    msg += f", 실패 {fail_cnt}개"
                st.toast(msg, icon="📊")
                st.rerun()
            
            st.markdown("<br>", unsafe_allow_html=True)
            
            # 종목 삭제 등 개별 관리 UI
            with st.expander("⚙️ 관심 종목 관리 (삭제)"):
                for stock in watched_for_consensus:
                    col_name, col_del = st.columns([4, 1])
                    with col_name:
                        st.write(f"**{stock['name']}** ({stock['symbol']})")
                    with col_del:
                        if st.button("🗑️ 삭제", key=f"del_consensus_{stock['id']}", help="종목 삭제"):
                            delete_stock(stock['id'])
                            st.toast(f"🗑️ {stock['name']} 삭제 완료", icon="🗑️")
                            st.rerun()
            
            st.markdown("<br>", unsafe_allow_html=True)
            
            # 데이터 요약
            summary = get_all_consensus_summary(user_id=user_id)
            
            # watched_for_consensus (리스트 안의 sqlite3.Row 객체)를 활용해 
            # stock_id 별로 group_name을 매핑할 수 있는 딕셔너리 생성
            group_map = {}
            for s in watched_for_consensus:
                group_map[s['id']] = s['group_name'] if s['group_name'] else "미지정 (기본)"
                
            consensus_stock_ids = list(group_map.keys())
            filtered_summary = [row for row in summary if row['stock_id'] in consensus_stock_ids]
            
            has_data = any(row['y2026'] is not None for row in filtered_summary)
            
            if has_data:
                def fmt_val(v):
                    if v is None: return "-"
                    v = float(v)
                    if abs(v) >= 10000: return f"{v/10000:,.1f}조"
                    else: return f"{v:,.0f}억"
                
                def calc_yoy(cur, prev):
                    if cur is None or prev is None or prev == 0: return "-"
                    rate = (float(cur) - float(prev)) / abs(float(prev)) * 100
                    sign = "+" if rate > 0 else ""
                    return f"{sign}{rate:.1f}%"
                
                # 정렬 옵션 확장
                sort_options = {
                    "종목명순": "name",
                    "26년 영업이익 높은순": "y2026_desc",
                    "27년 영업이익 높은순": "y2027_desc",
                    "28년 영업이익 높은순": "y2028_desc",
                    "27년 YoY 성장률 높은순": "yoy27_desc",
                    "28년 YoY 성장률 높은순": "yoy28_desc",
                }
                sort_key = st.selectbox(
                    "정렬 기준 (그룹 내 정렬)",
                    options=list(sort_options.keys()),
                    key="consensus_sort"
                )
                
                # 딕셔너리로 행(row) 변환 및 group_name 추가
                summary_list = []
                for row in filtered_summary:
                    r_dict = dict(row)
                    r_dict['group_name'] = group_map.get(row['stock_id'], "미지정 (기본)")
                    summary_list.append(r_dict)
                
                # 그룹별로 분리
                from collections import defaultdict
                grouped_data = defaultdict(list)
                for r in summary_list:
                    if r['y2026'] is not None or r['y2027'] is not None:
                        grouped_data[r['group_name']].append(r)
                
                # 정렬용 헬퍼 함수
                def _get_yoy(x, cur_yr, prev_yr):
                    if x[cur_yr] and x[prev_yr] and x[prev_yr] != 0:
                        return (x[cur_yr] - x[prev_yr]) / abs(x[prev_yr])
                    return -999999
                
                csv_header = "그룹명,종목코드,종목명,26년(E),27년(E),28년(E),YoY_26_27,YoY_27_28"
                csv_body = []
                
                # 그룹명을 알파벳/가나다 순으로 먼저 정렬해서 화면에 표시
                for g_name in sorted(grouped_data.keys()):
                    g_list = grouped_data[g_name]
                    
                    # 사용자가 선택한 기준으로 '그룹 내부' 정렬
                    sk = sort_options[sort_key]
                    if sk == "y2026_desc":
                        g_list.sort(key=lambda x: x['y2026'] or -999999, reverse=True)
                    elif sk == "y2027_desc":
                        g_list.sort(key=lambda x: x['y2027'] or -999999, reverse=True)
                    elif sk == "y2028_desc":
                        g_list.sort(key=lambda x: x['y2028'] or -999999, reverse=True)
                    elif sk == "yoy27_desc":
                        g_list.sort(key=lambda x: _get_yoy(x, 'y2027', 'y2026'), reverse=True)
                    elif sk == "yoy28_desc":
                        g_list.sort(key=lambda x: _get_yoy(x, 'y2028', 'y2027'), reverse=True)
                    else:
                        g_list.sort(key=lambda x: x['name'])
                    
                    st.markdown(f"#### 📁 {g_name} ({len(g_list)}종목)")
                    
                    table_rows = []
                    for row in g_list:
                        table_rows.append({
                            "종목": f"{row['name']} ({row['symbol']})",
                            "26년(E)": fmt_val(row['y2026']),
                            "27년(E)": fmt_val(row['y2027']),
                            "28년(E)": fmt_val(row['y2028']),
                            "YoY 26→27": calc_yoy(row['y2027'], row['y2026']),
                            "YoY 27→28": calc_yoy(row['y2028'], row['y2027']),
                            "수집일": row['updated_at'][:10] if row['updated_at'] else "-",
                        })
                        
                        # CSV 데이터 누적
                        yoy27 = calc_yoy(row['y2027'], row['y2026'])
                        yoy28 = calc_yoy(row['y2028'], row['y2027'])
                        csv_body.append(
                            f"{g_name},{row['symbol']},{row['name']},{row['y2026'] or ''},{row['y2027'] or ''},{row['y2028'] or ''},{yoy27},{yoy28}"
                        )
                    
                    st.dataframe(table_rows, use_container_width=True, hide_index=True)
                    st.markdown("<br>", unsafe_allow_html=True)
                
                consensus_csv = csv_header + "\\n" + "\\n".join(csv_body)
                st.download_button(
                    label="📄 컨센서스 전체 CSV 다운로드",
                    data=consensus_csv,
                    file_name="consensus_operating_profit_grouped.csv",
                    mime="text/csv",
                    key="consensus_csv_download"
                )
            else:
                st.info("📭 수집된 데이터가 없습니다. 위의 **📥 전체 수집 및 갱신** 버튼을 눌러주세요.")


    elif selected_menu == "📰 내 신문":
            st.markdown("---")
            st.header("📰 나만의 인터넷 신문 발행소")
            st.markdown("저장된 분석(인사이트)들을 카테고리별로 모아 하나의 멋진 신문 기사를 만들어보세요.")
            
            # 발간 기간 지정
            col_d1, col_d2, col_btn = st.columns([2, 2, 1])
            with col_d1:
                start_date = st.date_input("시작일", datetime.today() - timedelta(days=7))
            with col_d2:
                end_date = st.date_input("종료일", datetime.today())
                
            if start_date > end_date:
                st.error("종료일이 시작일보다 빠를 수 없습니다.")
                
            with col_btn:
                st.markdown("<br>", unsafe_allow_html=True)
                publish_btn = st.button("🔥 신문 발행하기", use_container_width=True)
                
            if publish_btn:
                # 1. 지정된 기간 내의 insights 조회
                all_insights = get_all_insights(user_id=user_id, include_analysis=True)
                target_insights = []
                for ins in all_insights:
                    if not ins['published_at']:
                        continue
                    pub_dt = datetime.fromisoformat(ins['published_at'].replace('Z', '+00:00')).replace(tzinfo=None)
                    # date 객체 타입 비교
                    if start_date <= pub_dt.date() <= end_date:
                        target_insights.append(ins)
                
                if not target_insights:
                    st.warning("⚠️ 선택하신 기간 내에 분석된 유튜브 영상(새로운 데이터)이 없습니다.")
                else:
                    # 2. 카테고리별 분류
                    categories = {'경제': [], 'IT': [], '문화': [], '그 외': []}
                    for ins in target_insights:
                        cat = ins['category'] if ins['category'] and ins['category'] in categories else '그 외'
                        categories[cat].append(ins)
                        
                    with st.spinner("🤖 수석 편집장 Gemini가 신문을 조판하고 있습니다..."):
                        final_newspaper = f"# 🗞️ Insight Magazine ({start_date.strftime('%Y-%m-%d')} ~ {end_date.strftime('%Y-%m-%d')})\n\n"
                        api_key = st.session_state.get('api_key', '')
                        
                        # 각 카테고리별 병렬 생성은 API 리밋 우려가 있으므로 순차 처리
                        for cat_name, ins_list in categories.items():
                            if ins_list:
                                compiled_text = ""
                                for i, ins in enumerate(ins_list):
                                    compiled_text += f"## [자료 {i+1}] {ins['title']}\n"
                                    compiled_text += f"{ins['analysis_result']}\n\n"
                                
                                st.toast(f"📝 '{cat_name}' 섹션 기사 작성 중...", icon="✍️")
                                section_article = generate_newspaper_section(cat_name, compiled_text, api_key)
                                
                                final_newspaper += f"---\n# 🏛️ [{cat_name} 섹션]\n\n{section_article}\n\n"
                        
                        # 3. 작성 완료 후 DB 저장
                        title = f"Insight Magazine ({start_date.strftime('%Y.%m.%d')} - {end_date.strftime('%Y.%m.%d')})"
                        target_period = f"{start_date.strftime('%Y-%m-%d')} ~ {end_date.strftime('%Y-%m-%d')}"
                        save_newspaper(user_id, title, target_period, final_newspaper)
                        st.success("🎉 신문 발행이 파이프라인에서 성공적으로 전송되었습니다!")
                        st.rerun()

            st.markdown("---")
            st.subheader("📚 보관중인 신문")
            newspapers = get_all_newspapers(user_id=user_id)
            
            if newspapers:
                for idx, news in enumerate(newspapers):
                    with st.expander(f"📰 {news['title']} (발행일: {news['created_at'][:10]})", expanded=(idx==0)):
                        st.caption(f"대상 기간: {news['target_period']}")
                        st.markdown(news['content'])
            else:
                st.info("아직 발행된 신문이 없습니다.")


    elif selected_menu == "📋 요약 데이터":
        st.markdown("---")
        st.header("📋 유튜브 요약 Raw 데이터")
        st.markdown("저장된 분석의 **제목**, **채널**, **업로드 날짜**, **요약 내용**을 텍스트로 확인할 수 있습니다. 복사하여 GPT 등에 활용하세요.")
        
        # 기간 선택 + 채널 필터
        col_period, col_channel = st.columns([1, 2])
        with col_period:
            raw_days_map = {"3일": 3, "7일": 7, "14일": 14, "28일": 28}
            raw_selected_label = st.selectbox(
                "📅 조회 기간",
                options=list(raw_days_map.keys()),
                index=0,
                key="raw_days_selector"
            )
            raw_selected_days = raw_days_map[raw_selected_label]
        
        # DB에서 해당 기간 insights 조회
        all_insights_raw = get_all_insights(user_id=user_id, include_analysis=True)
        cutoff_raw = datetime.utcnow() - timedelta(days=raw_selected_days)
        
        filtered_insights = []
        for ins in all_insights_raw:
            created_at_str = ins['created_at']
            try:
                created_dt = datetime.strptime(created_at_str[:19], '%Y-%m-%d %H:%M:%S')
            except Exception:
                continue
            if created_dt >= cutoff_raw:
                filtered_insights.append(ins)
        
        # 채널 목록 추출 및 필터 UI
        channel_set = set()
        for ins in filtered_insights:
            ch = ins['channel_title']
            if ch:
                channel_set.add(ch)
        channel_list = sorted(channel_set)
        
        with col_channel:
            if channel_list:
                selected_channels = st.multiselect(
                    "📺 채널 필터",
                    options=channel_list,
                    default=[],
                    key="raw_channel_filter",
                    placeholder="전체 채널 (필터 없음)"
                )
            else:
                selected_channels = []
                st.caption("📺 채널 정보가 없습니다.")
        
        # 채널 필터 적용
        if selected_channels:
            filtered_insights = [ins for ins in filtered_insights if ins['channel_title'] in selected_channels]
        
        if not filtered_insights:
            st.info(f"📭 최근 {raw_selected_days}일 내 저장된 분석이 없습니다.")
        else:
            channel_info = f" | 채널: {', '.join(selected_channels)}" if selected_channels else ""
            st.markdown(f"**총 {len(filtered_insights)}개의 분석 결과** (최근 {raw_selected_days}일{channel_info})")
            st.markdown("---")
            
            # 전체 텍스트를 하나로 합쳐서 복사 가능하게
            full_text_parts = []
            
            for idx, ins in enumerate(filtered_insights):
                title = ins['title'] if ins['title'] else f"영상 {ins['video_id'][:8]}..."
                analysis = ins['analysis_result'] or ""
                channel_name = ins['channel_title'] or "채널 미상"
                
                # 업로드 날짜 포맷팅
                pub_at = ins['published_at']
                if pub_at and isinstance(pub_at, str) and len(pub_at) >= 10:
                    pub_date_str = pub_at[:10]
                else:
                    pub_date_str = "날짜 미상"
                
                # JSON 형태의 analysis_result에서 analysis 필드만 추출
                display_text = analysis
                raw_analysis = analysis.strip()
                if raw_analysis.startswith('```'):
                    raw_analysis = re.sub(r'^```(json)?\s*', '', raw_analysis)
                if raw_analysis.endswith('```'):
                    raw_analysis = re.sub(r'\s*```$', '', raw_analysis)
                
                if raw_analysis.startswith('{'):
                    try:
                        fixed = raw_analysis
                        if not fixed.endswith('}'):
                            if fixed.count('"') % 2 != 0:
                                fixed += '"'
                            fixed += '\n}'
                        parsed = json.loads(fixed, strict=False)
                        if isinstance(parsed, dict) and 'analysis' in parsed:
                            display_text = parsed['analysis']
                    except Exception:
                        # 정규식으로 추출 시도
                        analysis_match = re.search(r'"analysis"\s*:\s*"(.*)', raw_analysis, re.DOTALL)
                        if analysis_match:
                            display_text = analysis_match.group(1).strip()
                            if display_text.endswith('```'):
                                display_text = display_text[:-3].strip()
                            if display_text.endswith('}'):
                                display_text = display_text[:-1].strip()
                            if display_text.endswith('"'):
                                display_text = display_text[:-1].strip()
                            display_text = display_text.replace('\\"', '"')
                
                # literal \n을 실제 줄바꿈으로 변환
                if '\\n' in display_text:
                    display_text = display_text.replace('\\n', '\n')
                
                # 개별 항목 표시 (채널명 + 업로드 날짜 포함)
                part = f"{'='*60}\n[{idx+1}] {title}\n📺 채널: {channel_name}  |  📅 업로드: {pub_date_str}\n{'='*60}\n\n{display_text}"
                full_text_parts.append(part)
            
            # 전체 텍스트
            full_text = "\n\n\n".join(full_text_parts)
            
            # 필터 상태를 key에 반영하여 캐시 무효화
            filter_key = f"{raw_selected_days}_{'_'.join(sorted(selected_channels)) if selected_channels else 'all'}"
            
            # 복사 버튼 (다운로드로 대체 - Streamlit은 클립보드 복사가 기본 제공 안 됨)
            col_dl, col_info = st.columns([1, 4])
            with col_dl:
                st.download_button(
                    label="📄 텍스트 다운로드",
                    data=full_text,
                    file_name=f"youtube_summaries_{raw_selected_days}days.txt",
                    mime="text/plain",
                    key=f"raw_download_{filter_key}"
                )
            with col_info:
                st.caption(f"💡 아래 텍스트를 직접 복사하거나, 다운로드 버튼을 사용하세요.")
            
            # 영상별 expander로 분할 표시 (대용량 text_area 크래시 방지)
            for idx, ins in enumerate(filtered_insights):
                title = ins['title'] if ins['title'] else f"영상 {ins['video_id'][:8]}..."
                channel_name = ins['channel_title'] or "채널 미상"
                pub_at = ins['published_at']
                pub_date_str = pub_at[:10] if pub_at and isinstance(pub_at, str) and len(pub_at) >= 10 else "날짜 미상"
                
                with st.expander(f"[{idx+1}] {title}  —  📺 {channel_name}  |  📅 {pub_date_str}", expanded=False):
                    # full_text_parts에서 해당 인덱스의 텍스트를 가져옴
                    st.text(full_text_parts[idx])

    elif selected_menu == "📖 위키":
        wiki_api_key = st.session_state.get('api_key', '')
        render_wiki_tab(db_path=str(DB_PATH), user_id=user_id, api_key=wiki_api_key)

    elif selected_menu == "💬 RAG 챗봇":
        st.subheader("💬 내 지식베이스 챗봇 (RAG)")
        st.write("지금까지 분석한 영상들의 내용을 바탕으로 무엇이든 물어보세요!")
        
        # 세션 관리를 위한 상태 초기화
        if 'current_rag_session_id' not in st.session_state:
            st.session_state.current_rag_session_id = None
        if 'rag_messages' not in st.session_state:
            st.session_state.rag_messages = []

        # 상단 필터 및 옵션
        with st.expander("🔧 검색 필터 및 설정", expanded=False):
            filter_col1, filter_col2, filter_col3 = st.columns([3, 3, 2])
            with filter_col1:
                rag_period = st.selectbox(
                    "📅 기간 필터",
                    ["전체", "최근 7일", "최근 14일", "최근 30일"],
                    index=0,
                    key="rag_period"
                )
            with filter_col2:
                rag_category = st.selectbox(
                    "🏷️ 카테고리 필터",
                    ["전체", "경제", "IT", "문화", "그 외"],
                    index=0,
                    key="rag_category"
                )
            with filter_col3:
                st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                if st.button("🗑️ 현재 대화 비우기", use_container_width=True, key="clear_chat"):
                    st.session_state.rag_messages = []
                    if user_id:
                        clear_rag_history(user_id, session_id=st.session_state.current_rag_session_id)
                    st.toast("현재 대화 기록이 초기화되었습니다. 🗑️")
                    st.rerun()

        # 1. 채팅 영역 컨테이너 생성
        chat_container = st.container()

        # 2. 초기 로드 (현재 선택된 세션이 없으면 비어있는지 확인)
        if user_id and st.session_state.current_rag_session_id is not None and not st.session_state.rag_messages:
            st.session_state.rag_messages = get_rag_history(user_id, session_id=st.session_state.current_rag_session_id)
            
        with chat_container:
            for chat in st.session_state.rag_messages:
                with st.chat_message("user"):
                    st.write(chat['query'])
                with st.chat_message("assistant"):
                    st.write(chat['response'])
                
        # 3. 새로운 질문 입력 받기
        rag_query = st.chat_input("질문을 입력하세요 (예: 최근 경제 영상들의 공통 메시지를 정리해줘)...")
        
        if rag_query:
            with chat_container:
                # 질문 즉시 렌더링
                with st.chat_message("user"):
                    st.write(rag_query)
                    
                # 답변 생성 및 렌더링
                with st.chat_message("assistant"):
                    with st.spinner("지식베이스 검색 및 답변 생성 중 (Agentic RAG)..."):
                        try:
                            rag_api_key = st.session_state.get('api_key', '')
                            if not rag_api_key:
                                st.error("API 키가 설정되지 않았습니다. 사이드바에서 설정해주세요.")
                                st.stop()
                                
                            agent = RAGAgent(
                                db_path=str(DB_PATH),
                                chroma_path='chroma_db',
                                api_key=rag_api_key,
                                user_id=user_id
                            )
                            
                            filters = {}
                            if rag_category != "전체":
                                filters['category'] = rag_category
                                
                            if rag_period != "전체":
                                period_days = {"최근 7일": 7, "최근 14일": 14, "최근 30일": 30}
                                cutoff_date = (datetime.utcnow() - timedelta(days=period_days[rag_period])).strftime("%Y-%m-%d")
                                filters['cutoff_date'] = cutoff_date
                                
                            # 답변 생성 (이전 대화 컨텍스트 전달)
                            response = agent.answer(rag_query, filters=filters, chat_history=st.session_state.rag_messages)
                            
                            # (5) 결과 출력
                            st.write(response.answer)
                            
                            # Source Citation
                            if response.citations:
                                st.markdown("---")
                                st.markdown("**📑 참고 자료 (근거)**")
                                for idx, c in enumerate(response.citations):
                                    link = f" [📎 원본]({c.url})" if c.url else ""
                                    date_str = f" ({c.date})" if c.date else ""
                                    st.markdown(f"**[{idx+1}] {c.title}{date_str}**{link}\n> {c.excerpt}")
                            
                            # 디버그 로그
                            with st.expander("🛠️ RAG 검색 로그 보기"):
                                st.json(response.retrieval_log)
                            
                            st.session_state.rag_messages.append({'query': rag_query, 'response': response.answer})
                            
                            # DB 저장 (멀티 세션 로직)
                            if user_id:
                                # 새 대화면 세션 생성
                                if st.session_state.current_rag_session_id is None:
                                    title = rag_query[:30] + ("..." if len(rag_query) > 30 else "")
                                    new_id = create_rag_session(user_id, title)
                                    st.session_state.current_rag_session_id = new_id
                                
                                save_rag_chat(
                                    user_id=user_id, 
                                    query=rag_query, 
                                    response=response.answer, 
                                    session_id=st.session_state.current_rag_session_id
                                )
                                
                        except Exception as e:
                            st.error(f"RAG 검색/답변 중 오류가 발생했습니다: {e}")
                            
            # 상태 변경 반영을 위해 리런
            st.rerun()

import sys
def _dbg(msg):
    sys.stderr.write(f"{msg}\n")
    sys.stderr.flush()

_dbg(f"[BOOT] __name__ = {__name__}")
if __name__ == "__main__":
    _dbg("[BOOT] main() 호출됨 via __main__")
    main()
else:
    # Streamlit 서버 환경에서 실행 시 main() 호출, 단위 테스트/배치 임포트 시에는 스킵
    if "unittest" not in sys.modules and not os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("TESTING"):
        _dbg("[BOOT] __name__ != __main__, main() 직접 호출")
        main()
