"""구독 피드 분석 완료 항목의 insight_id 매핑 단위 테스트"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.core.db import close_thread_connections
from backend.services import feed


class TestFeedInsightIds(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "feed_test.db"
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE insights (id INTEGER PRIMARY KEY AUTOINCREMENT, video_id TEXT NOT NULL, user_id INTEGER)")
        conn.executemany(
            "INSERT INTO insights (video_id, user_id) VALUES (?, ?)",
            [
                ("vidA", 1),   # id=1 (이전 분석)
                ("vidA", 1),   # id=2 (최신 재분석)
                ("vidB", 1),   # id=3
                ("vidC", 2),   # id=4 (다른 사용자)
            ],
        )
        conn.commit()
        conn.close()

    def tearDown(self) -> None:
        close_thread_connections()
        self.tmp.cleanup()

    def test_returns_latest_insight_id_per_video_for_user(self) -> None:
        self.assertEqual(feed.analyzed_insight_ids(self.db, 1), {"vidA": 2, "vidB": 3})
        self.assertEqual(feed.analyzed_insight_ids(self.db, 2), {"vidC": 4})
        self.assertEqual(feed.analyzed_insight_ids(self.db, 99), {})


if __name__ == "__main__":
    unittest.main()
