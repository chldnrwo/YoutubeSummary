# -*- coding: utf-8 -*-
"""
load_test_transcripts.py
=============================================================================
테스트 영상 자막 로더:
1. 사용자가 제공하는 외부 TXT 파일(tests/transcripts/eWbLdwLtixU.txt 등) 우선 로드
2. 로컬 SQLite DB(insights.db) 레코드 로드
=============================================================================
"""

import os
import sqlite3
from typing import Optional, Tuple

TRANSCRIPT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'transcripts')
os.makedirs(TRANSCRIPT_DIR, exist_ok=True)

def get_transcript_for_test(video_id: str, db_id: Optional[int] = None) -> Tuple[str, str]:
    """
    영상 ID에 해당하는 자막 로드
    - 반환: (transcript_text, source_description)
    """
    # 1. 외부 TXT 파일 확인 (최우선)
    custom_txt_path = os.path.join(TRANSCRIPT_DIR, f"{video_id}.txt")
    if os.path.exists(custom_txt_path):
        with open(custom_txt_path, 'r', encoding='utf-8') as f:
            text = f.read().strip()
        if text:
            return text, f"로컬 파일 직접 로드 ({custom_txt_path}, {len(text):,}자)"

    # 2. 로컬 SQLite DB 확인
    conn = sqlite3.connect('insights.db')
    c = conn.cursor()
    if db_id:
        c.execute("SELECT video_id, title, transcript FROM insights WHERE id = ?", (db_id,))
    else:
        c.execute("SELECT video_id, title, transcript FROM insights WHERE video_id = ? ORDER BY id DESC LIMIT 1", (video_id,))
    row = c.fetchone()
    conn.close()

    if row and row[2]:
        vid, title, transcript = row
        return transcript, f"로컬 DB 로드 (DB ID {db_id or vid}, 제목: '{title[:30]}...', {len(transcript):,}자)"

    raise FileNotFoundError(
        f"자막을 찾을 수 없습니다. '{custom_txt_path}' 경로에 자막 텍스트 파일을 배치하거나 유효한 DB ID를 지정하십시오."
    )
