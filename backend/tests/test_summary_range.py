"""요약 Raw 데이터 기간 직접 지정(start_date ~ end_date) 단위 테스트"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from backend.core.db import close_thread_connections
from backend.services import insights


def _seed_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            video_url TEXT,
            title TEXT,
            analysis_result TEXT,
            created_at TEXT,
            user_id INTEGER,
            published_at TEXT,
            category TEXT,
            channel_title TEXT
        )
    """)
    rows = [
        # KST 2026-07-12 23:59:59 (= UTC 2026-07-12 14:59:59) → 7/13 시작 경계 직전 (제외 대상)
        ("v1", "https://youtu.be/v1", "경계 직전 영상", "요약1", "2026-07-12 14:59:59", 1, "2026-07-12T14:00:00Z", "경제", "채널A"),
        # KST 2026-07-13 00:00:00 (= UTC 2026-07-12 15:00:00) → 7/13 시작 경계 정확히 포함
        ("v2", "https://youtu.be/v2", "7월13일 자정 영상", "요약2", "2026-07-12 15:00:00", 1, "2026-07-12T14:30:00Z", "경제", "채널A"),
        # KST 2026-07-13 23:59:59 (= UTC 2026-07-13 14:59:59) → 7/13 종료 경계 정확히 포함
        ("v3", "https://youtu.be/v3", "7월13일 밤 영상", "요약3", "2026-07-13 14:59:59", 1, "2026-07-13T10:00:00Z", "주식", "채널B"),
        # KST 2026-07-14 00:00:00 (= UTC 2026-07-13 15:00:00) → 7/13 종료 경계 직후 (7/14 포함)
        ("v4", "https://youtu.be/v4", "7월14일 자정 영상", "요약4", "2026-07-13 15:00:00", 1, "2026-07-13T14:00:00Z", "주식", "채널B"),
        # KST 2026-07-14 12:00:00 (= UTC 2026-07-14 03:00:00) → 인스타 릴스
        ("ig:reel1", "https://instagram.com/reel/1", "인스타 릴스", "릴스요약", "2026-07-14 03:00:00", 1, None, "기타", "인스타채널"),
        # 다른 사용자 데이터
        ("v5", "https://youtu.be/v5", "타사용자 영상", "타요약", "2026-07-13 05:00:00", 2, "2026-07-13T05:00:00Z", "경제", "채널A"),
    ]
    conn.executemany(
        "INSERT INTO insights (video_id, video_url, title, analysis_result, created_at, user_id, published_at, category, channel_title) VALUES (?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


class TestSummaryDateRange(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"
        _seed_db(self.db)

    def tearDown(self) -> None:
        close_thread_connections()
        self.tmp.cleanup()

    def test_single_kst_day_boundaries(self) -> None:
        res = insights.summary_data(self.db, 1, source="youtube", start_date="2026-07-13", end_date="2026-07-13")
        titles = [i["title"] for i in res["items"]]
        self.assertEqual(titles, ["7월13일 밤 영상", "7월13일 자정 영상"])
        self.assertEqual(res["channels"], ["채널A", "채널B"])

    def test_multi_day_with_channel_and_source_filter(self) -> None:
        yt = insights.summary_data(self.db, 1, source="youtube", start_date=date(2026, 7, 13), end_date=date(2026, 7, 14))
        self.assertEqual([i["title"] for i in yt["items"]], ["7월14일 자정 영상", "7월13일 밤 영상", "7월13일 자정 영상"])

        yt_ch = insights.summary_data(self.db, 1, channels=["채널A"], source="youtube", start_date="2026-07-13", end_date="2026-07-14")
        self.assertEqual([i["title"] for i in yt_ch["items"]], ["7월13일 자정 영상"])
        self.assertEqual(yt_ch["channels"], ["채널A", "채널B"])

        ig = insights.summary_data(self.db, 1, source="instagram", start_date="2026-07-13", end_date="2026-07-14")
        self.assertEqual([i["title"] for i in ig["items"]], ["인스타 릴스"])

    def test_days_mode_backward_compatible(self) -> None:
        res = insights.summary_data(self.db, 1, days=3, now=datetime(2026, 7, 15, 0, 0, 0), source="youtube")
        self.assertEqual(len(res["items"]), 4)

    def test_invalid_date_arguments(self) -> None:
        with self.assertRaises(ValueError):
            insights.summary_data(self.db, 1, start_date="2026-07-15", end_date="2026-07-13")
        with self.assertRaises(ValueError):
            insights.summary_data(self.db, 1, start_date="2026-07-13")
        with self.assertRaises(ValueError):
            insights.summary_data(self.db, 1, end_date="2026-07-13")


if __name__ == "__main__":
    unittest.main()
