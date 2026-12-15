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


def pytest_collection_modifyitems(config, items):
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
def prod_copy_rw(tmp_path, prod_copy_migrated) -> Path:
    """쓰기 테스트용 개별 복제본"""
    d = tmp_path / "insights.db"
    _sqlite_copy(prod_copy_migrated, d)
    return d


@pytest.fixture()
def empty_db(tmp_path) -> Path:
    """기준 스키마만 있는 빈 DB"""
    from backend.core.migrations import migrate

    d = tmp_path / "empty.db"
    migrate(d)
    return d


@pytest.fixture()
def chroma_copy(tmp_path) -> Path:
    if not TEST_DATA_CHROMA.exists():
        pytest.skip("data/test/chroma_db 없음")
    d = tmp_path / "chroma_db"
    shutil.copytree(TEST_DATA_CHROMA, d)
    return d
