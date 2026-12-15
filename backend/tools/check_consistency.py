"""
검색 색인 정합성 점검·복구 (FTS · Chroma ↔ insights) — 전환/롤백 직전·직후에 실행 (RUNBOOK 4·6절, ADR-019)

레거시(Streamlit)는 재분석·삭제 때 FTS를 갱신하지 않고 Chroma도 직접(PersistentClient) 쓰므로, 두 시스템을 오가면
색인이 어긋날 수 있다. 이 도구는 **읽기 전용 점검이 기본**이며, 복구는 옵션을 명시해야 실행된다.

  python -m backend.tools.check_consistency                    # 점검만 (종료 코드 0=정합, 1=불일치)
  python -m backend.tools.check_consistency --fix-fts          # FTS 'rebuild' (콘텐츠 테이블 기준, 외부 API 호출 없음)
  python -m backend.tools.check_consistency --fix-chroma-extra # insights에 없는 Chroma 문서 삭제 (외부 API 호출 없음)
  python -m backend.tools.check_consistency --enqueue-missing  # 빠진 Chroma 문서를 index_insight 작업으로 등록 (Worker가 임베딩 → Gemini 임베딩 호출 발생)

주의: 복구는 서비스(레거시·신규 모두)를 멈춘 상태에서 실행한다. Chroma는 CHROMA_HOST가 있으면 서버 경유, 없으면 로컬 디렉터리를 연다.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from backend.core.db import connect


def check_fts(db: Path) -> dict:
    conn = connect(db)
    try:
        n_rows = conn.execute("SELECT COUNT(*) FROM insights").fetchone()[0]
        try:
            n_idx = conn.execute("SELECT COUNT(*) FROM insights_fts_docsize").fetchone()[0]
        except sqlite3.DatabaseError:
            n_idx = None
        ok, detail = True, "ok"
        try:
            conn.execute("INSERT INTO insights_fts(insights_fts, rank) VALUES('integrity-check', 1)")
        except sqlite3.DatabaseError as e:
            ok, detail = False, str(e)
        orphan = None
        if n_idx is not None:
            orphan = conn.execute("SELECT COUNT(*) FROM insights_fts_docsize d LEFT JOIN insights i ON i.id = d.id "
                                  "WHERE i.id IS NULL").fetchone()[0]
            missing = conn.execute("SELECT COUNT(*) FROM insights i LEFT JOIN insights_fts_docsize d ON d.id = i.id "
                                   "WHERE d.id IS NULL").fetchone()[0]
        else:
            missing = None
        consistent = ok and not orphan and not missing
        return {"insights": n_rows, "fts_docs": n_idx, "orphan_fts": orphan, "missing_fts": missing,
                "integrity_check": detail, "consistent": consistent}
    finally:
        conn.close()


def fix_fts(db: Path) -> None:
    conn = connect(db)
    try:
        conn.execute("INSERT INTO insights_fts(insights_fts) VALUES('rebuild')")
        conn.commit()
    finally:
        conn.close()


def check_chroma(db: Path, collection=None) -> dict:
    """insights 행 ↔ Chroma 문서(id `insight_{id}_{video_id}`) 비교"""
    from backend.core import chroma

    col = collection if collection is not None else chroma.collection()
    conn = connect(db)
    try:
        expected = {chroma.doc_id(r[0], r[1]): r[0] for r in conn.execute("SELECT id, video_id FROM insights")}
    finally:
        conn.close()
    present = set(col.get(include=[])["ids"])
    extra = sorted(present - set(expected))
    missing = sorted(set(expected) - present)
    return {"insights": len(expected), "chroma_docs": len(present), "extra": extra, "missing": missing,
            "missing_insight_ids": sorted(expected[m] for m in missing),
            "consistent": not extra and not missing}


def fix_chroma_extra(extra_ids: list[str], collection=None) -> int:
    from backend.core import chroma

    col = collection if collection is not None else chroma.collection()
    with chroma.write_lock():
        for i in range(0, len(extra_ids), 500):
            col.delete(ids=extra_ids[i:i + 500])
    return len(extra_ids)


def enqueue_missing(db: Path, insight_ids: list[int]) -> int:
    from backend.core.migrations import migrate
    from backend.services import jobs as jobq

    migrate(db)
    n = 0
    for iid in insight_ids:
        _, created = jobq.enqueue(db, "index_insight", {"insight_id": iid}, dedupe_key=f"index:{iid}", max_attempts=5)
        n += int(created)
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path)
    ap.add_argument("--fix-fts", action="store_true")
    ap.add_argument("--fix-chroma-extra", action="store_true")
    ap.add_argument("--enqueue-missing", action="store_true")
    ap.add_argument("--skip-chroma", action="store_true")
    args = ap.parse_args(argv)

    from backend.core import chroma
    from backend.core.config import get_settings

    settings = get_settings()
    db = args.db or settings.db_path
    if not args.skip_chroma:
        chroma.configure(settings)

    fts = check_fts(db)
    print("[FTS]", json.dumps(fts, ensure_ascii=False))
    if args.fix_fts and not fts["consistent"]:
        fix_fts(db)
        fts = check_fts(db)
        print("[FTS] 재구축 후:", json.dumps(fts, ensure_ascii=False))
    ok = fts["consistent"]

    if not args.skip_chroma:
        ch = check_chroma(db)
        print("[CHROMA]", json.dumps({k: (v if not isinstance(v, list) else f"{len(v)}건") for k, v in ch.items()},
                                     ensure_ascii=False))
        if args.fix_chroma_extra and ch["extra"]:
            print(f"[CHROMA] 불필요 문서 {fix_chroma_extra(ch['extra'])}건 삭제")
        if args.enqueue_missing and ch["missing_insight_ids"]:
            print(f"[CHROMA] 빠진 문서 {enqueue_missing(db, ch['missing_insight_ids'])}건 index_insight 작업 등록 (Worker가 처리)")
        after = check_chroma(db)
        ok = ok and (after["consistent"] or (args.enqueue_missing and not after["extra"]))
    print("결과:", "정합" if ok else "불일치 — 위 옵션으로 복구")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
