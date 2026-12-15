"""
공통 테스트 픽스처

- 모든 테스트는 APP_ENV=test, LLM_MODE=mock 으로 실행됩니다.
- 운영 사본(data/test/insights.db)은 세션당 1회 임시 디렉터리로 복제하여 사용합니다 (원본 사본 불변).
- live 마커 테스트는 명시적으로 `-m live`를 줄 때만 실행됩니다.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATA_DB = REPO_ROOT / "data" / "test" / "insights.db"
TEST_DATA_CHROMA = REPO_ROOT / "data" / "test" / "chroma_db"

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("LLM_MODE", "mock")
os.environ.setdefault("PYTHONUTF8", "1")


_PROD_FIXTURES = {"prod_copy_pristine", "prod_copy_migrated", "prod_copy_rw", "chroma_copy"}


def pytest_collection_modifyitems(config, items):
    # 운영 사본(data/test)이 필요한 테스트에는 prod_copy 마커를 붙임 → `-m "not prod_copy"`로 사본 없이 실행 가능 (M5).
    # 사본이 없으면 해당 fixture가 skip 처리하므로 CI에서도 안전.
    for item in items:
        if _PROD_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.prod_copy)
    if "live" in (config.getoption("-m") or ""):
        return
    skip_live = pytest.mark.skip(reason="live 테스트는 -m live 로만 실행")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


def _sqlite_copy(src: Path, dst: Path) -> None:
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    s.backup(d)
    d.close()
    s.close()


@pytest.fixture(scope="session")
def prod_copy_pristine(tmp_path_factory) -> Path:
    """운영 사본의 세션 공용 복제본 (읽기 전용으로만 사용)"""
    if not TEST_DATA_DB.exists():
        pytest.skip("data/test/insights.db 없음")
    d = tmp_path_factory.mktemp("pristine") / "insights.db"
    _sqlite_copy(TEST_DATA_DB, d)
    return d


@pytest.fixture(scope="session")
def prod_copy_migrated(tmp_path_factory, prod_copy_pristine) -> Path:
    """마이그레이션이 적용된 운영 사본 (세션 공용, 읽기 위주 테스트용)"""
    from backend.core.migrations import migrate

    d = tmp_path_factory.mktemp("migrated") / "insights.db"
    _sqlite_copy(prod_copy_pristine, d)
    migrate(d)
    return d


@pytest.fixture()
def prod_copy_rw(tmp_path, prod_copy_migrated):
    """쓰기 테스트용 개별 복제본"""
    d = tmp_path / "insights.db"
    _sqlite_copy(prod_copy_migrated, d)
    yield d
    for suffix in ("", "-wal", "-shm"):  # 220MB 사본이 테스트마다 쌓여 디스크가 차지 않도록 가능하면 즉시 삭제
        try:
            Path(str(d) + suffix).unlink(missing_ok=True)
        except PermissionError:  # Windows: 스레드 연결 풀이 아직 파일을 잡고 있으면 건너뜀(pytest가 이후 정리)
            pass


@pytest.fixture()
def empty_db(tmp_path) -> Path:
    """기준 스키마만 있는 빈 DB"""
    from backend.core.migrations import migrate

    d = tmp_path / "empty.db"
    migrate(d)
    return d


@pytest.fixture()
def chroma_copy(tmp_path):
    if not TEST_DATA_CHROMA.exists():
        pytest.skip("data/test/chroma_db 없음")
    d = tmp_path / "chroma_db"
    shutil.copytree(TEST_DATA_CHROMA, d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 합성 데이터 (운영 사본 불필요, M5)
@pytest.fixture()
def synth_db(empty_db) -> Path:
    """마이그레이션된 빈 DB + 사용자 2명(UC1·UC2)과 사용자 1의 분석 3건(FTS 포함)"""
    conn = sqlite3.connect(empty_db)
    conn.execute("INSERT INTO users (id, channel_id, name) VALUES (1, 'UC1', '사용자1')")
    conn.execute("INSERT INTO users (id, channel_id, name) VALUES (2, 'UC2', '사용자2')")
    for i in range(1, 4):
        conn.execute("""INSERT INTO insights (id, video_id, video_url, title, transcript, analysis_result, user_id,
                        published_at, category, channel_title, model_name) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                     (i, f"vid{i:08d}", f"https://www.youtube.com/watch?v=vid{i:08d}", f"제목{i}", f"자막{i}",
                      f"## 분석{i}\n반도체", 1, "2026-12-14T00:00:00Z", "IT/반도체", "채널", "gemini-3.5-flash-lite"))
        conn.execute("INSERT INTO insights_fts(rowid, title, analysis_result, transcript) VALUES (?,?,?,?)",
                     (i, f"제목{i}", f"## 분석{i}\n반도체", f"자막{i}"))
    conn.commit()
    conn.close()
    return empty_db
