"""
분석 품질·RAG 품질 기준선 측정 (실제 Gemini 호출 — 상한 엄수)

사용 예:
    python -m backend.bench.quality_baseline --label before --impl legacy
    python -m backend.bench.quality_baseline --label after  --impl new

- 분석: 골든셋 3개 영상 × runs(기본 3) = 최대 9회 호출 (gemini-3.5-flash-lite, 운영 기본 경로)
- RAG: 고정 질의 15개 (질의 분석·리랭크·답변 각 1회 + 임베딩)
- 원본 출력은 data/baseline/<label>/ (gitignore), 요약 지표는 docs/migration/baseline/<label>_summary.json
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import statistics
import sys
import time
from pathlib import Path

from backend.tools.legacy_loader import ANALYSIS_NAMES, REPO_ROOT, load_legacy

TEST_DB = REPO_ROOT / "data" / "test" / "insights.db"
TEST_CHROMA = REPO_ROOT / "data" / "test" / "chroma_db"
CONFIG = REPO_ROOT / "config.json"

MAX_ANALYSIS_CALLS = 9
MAX_RAG_QUERIES = 15

RAG_QUERIES = [
    ("최근 반도체 메모리 업황에 대한 공통적인 전망을 정리해줘", None),
    ("HBM 공급 부족이 언제까지 이어질 것으로 보나요?", None),
    ("미국 연준 금리 인하 시점에 대한 의견들을 비교해줘", None),
    ("엔비디아에 대해 부정적인 의견이 있었나?", None),
    ("코스피 전망에서 자주 언급된 리스크 요인은?", None),
    ("환율 상승이 한국 증시에 미치는 영향", None),
    ("AI 데이터센터 전력 수요 관련 내용", None),
    ("삼성전자와 SK하이닉스 비교", None),
    ("부동산 시장 전망", None),
    ("트럼프 관세 정책의 영향", None),
    ("빅테크 CAPEX 증가 추세에 대한 분석", "경제"),
    ("2차전지 산업 전망", None),
    ("미국 국채 금리와 성장주의 관계", None),
    ("헤지펀드나 기관 투자자 동향", None),
    ("최근 영상들의 공통 메시지를 요약해줘", None),
][:MAX_RAG_QUERIES]


def _guard_paths() -> None:
    """운영 원본 경로 사용 방지"""
    for p in (TEST_DB, TEST_CHROMA):
        if not p.exists():
            sys.exit(f"[GUARD] 테스트 데이터가 없습니다: {p}")
        if p.resolve() in {(REPO_ROOT / "insights.db").resolve(), (REPO_ROOT / "chroma_db").resolve()}:
            sys.exit("[GUARD] 운영 원본 경로는 사용할 수 없습니다.")


def _load_golden_set() -> list[dict]:
    import sqlite3
    sys.path.insert(0, str(REPO_ROOT))
    conn = sqlite3.connect(f"file:{TEST_DB}?mode=ro", uri=True)
    rows = {r[0]: r for r in conn.execute(
        "SELECT id, video_id, title, transcript FROM insights WHERE id IN (861, 1718)")}
    conn.close()
    alsangmu = (REPO_ROOT / "tests" / "transcripts" / "eWbLdwLtixU.txt").read_text(encoding="utf-8").strip()
    gt861 = json.loads((REPO_ROOT / "tests" / "results" / "id861_ground_truth.json").read_text(encoding="utf-8"))
    return [
        {"key": "id861", "video_id": rows[861][1], "transcript": rows[861][3], "gt": gt861},
        {"key": "alsangmu", "video_id": "eWbLdwLtixU", "transcript": alsangmu},
        {"key": "id1718", "video_id": rows[1718][1], "transcript": rows[1718][3]},
    ]


_COST_RE = re.compile(r"Prompt: ([\d,]+), Candidates: ([\d,]+), Thoughts: ([\d,]+).*?Time: ([\d.]+)s")


def _structure_metrics(title: str, category: str, body: str) -> dict:
    return {
        "parsed_title": title != "분석 완료",
        "category": category,
        "chars": len(body),
        "part_headings": len(re.findall(r"^#{1,3}\s*Part\s*\d", body, re.M)),
        "headings": len(re.findall(r"^#{1,4}\s", body, re.M)),
        "numbers": len(re.findall(r"\d+(?:\.\d+)?\s?(?:%|조|억|달러|원|배|bp)", body)),
    }


def run_analysis(analyze_fn, api_key: str, runs: int, out_dir: Path) -> list[dict]:
    from tests.run_comprehensive_evaluation import evaluate_alsangmu, evaluate_id861

    results = []
    calls = 0
    for item in _load_golden_set():
        for i in range(runs):
            if calls >= MAX_ANALYSIS_CALLS:
                break
            calls += 1
            buf = io.StringIO()
            t0 = time.time()
            with contextlib.redirect_stdout(buf):
                title, category, body, model = analyze_fn(item["transcript"], api_key)
            elapsed = time.time() - t0
            log = buf.getvalue()
            m = _COST_RE.search(log)
            rec = {"key": item["key"], "run": i, "model": model, "latency_s": round(elapsed, 2),
                   **_structure_metrics(title, category, body)}
            if m:
                rec.update(prompt_tokens=int(m[1].replace(",", "")), cand_tokens=int(m[2].replace(",", "")),
                           thought_tokens=int(m[3].replace(",", "")))
            if item["key"] == "id861":
                ev = evaluate_id861(body, item["gt"])
                rec["eval"] = {k: v for k, v in ev.items() if isinstance(v, (int, float, str))}
            elif item["key"] == "alsangmu":
                ev = evaluate_alsangmu(body)
                rec["eval"] = {k: v for k, v in ev.items() if isinstance(v, (int, float, str))}
            (out_dir / f"analysis_{item['key']}_{i}.md").write_text(f"# TITLE: {title}\n# CATEGORY: {category}\n\n{body}", encoding="utf-8")
            results.append(rec)
            print(f"[ANALYSIS] {item['key']} run{i}: {elapsed:.1f}s, {rec['chars']} chars", file=sys.stderr)
    return results


def run_rag(agent_cls, rag_module, api_key: str, out_dir: Path, stream: bool = False) -> list[dict]:
    """stream=True: 신규 경로(rag_stream shim)로 최종 답변을 스트리밍하며 첫 토큰 시각(TTFT)을 기록"""
    captured: dict = {}
    tls = None
    if stream:
        from backend.services import rag_stream
        rag_stream.install()
        tls = rag_stream._tls
    orig_hybrid = rag_module.hybrid_search

    def recording_hybrid(**kw):
        res = orig_hybrid(**kw)
        captured["hybrid"] = [r.insight_id for r in res]
        return res

    rag_module.hybrid_search = recording_hybrid
    results = []
    try:
        for q, cat in RAG_QUERIES:
            captured.clear()
            agent = agent_cls(db_path=str(TEST_DB), chroma_path=str(TEST_CHROMA), api_key=api_key, user_id=1)
            t0 = time.time()
            first: dict = {}
            if tls is not None:
                tls.sink = lambda text: (text and "t" not in first) and first.update(t=time.time())
            try:
                resp = agent.answer(q, filters={"category": cat} if cat else None)
            finally:
                if tls is not None:
                    tls.sink = None
            elapsed = time.time() - t0
            top = next((s for s in resp.retrieval_log if s.get("step") == 2), {})
            results.append({
                "query": q, "category": cat, "latency_s": round(elapsed, 2),
                "hybrid_top30": captured.get("hybrid", []),
                "reranked_top5": [d["id"] for d in top.get("top_docs", [])],
                "citations": [c.source_id for c in resp.citations],
                "answer_chars": len(resp.answer),
                **({"ttft_s": round(first["t"] - t0, 2)} if "t" in first else {}),
            })
            print(f"[RAG] {q[:20]}… {elapsed:.1f}s", file=sys.stderr)
    finally:
        rag_module.hybrid_search = orig_hybrid
    (out_dir / "rag.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def summarize(analysis: list[dict], rag: list[dict]) -> dict:
    out: dict = {"analysis": {}, "rag": {}}
    for key in sorted({a["key"] for a in analysis}):
        rows = [a for a in analysis if a["key"] == key]
        s = {
            "runs": len(rows),
            "parsed_title_rate": sum(r["parsed_title"] for r in rows) / len(rows),
            "categories": sorted({r["category"] for r in rows}),
            "chars_median": statistics.median(r["chars"] for r in rows),
            "part_headings_min": min(r["part_headings"] for r in rows),
            "numbers_median": statistics.median(r["numbers"] for r in rows),
            "latency_median_s": statistics.median(r["latency_s"] for r in rows),
        }
        evals = [r["eval"] for r in rows if "eval" in r]
        if evals:
            for k in evals[0]:
                vals = [e[k] for e in evals if isinstance(e.get(k), (int, float))]
                if vals:
                    s[f"eval_{k}_min"] = min(vals)
                    s[f"eval_{k}_median"] = statistics.median(vals)
        out["analysis"][key] = s
    if rag:
        out["rag"] = {
            "queries": len(rag),
            "latency_median_s": statistics.median(r["latency_s"] for r in rag),
            "latency_max_s": max(r["latency_s"] for r in rag),
            "answers_nonempty": sum(r["answer_chars"] > 0 for r in rag),
        }
        ttft = [r["ttft_s"] for r in rag if "ttft_s" in r]
        if ttft:
            out["rag"]["ttft_median_s"] = statistics.median(ttft)
            out["rag"]["ttft_max_s"] = max(ttft)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--impl", choices=["legacy", "new"], default="legacy")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--skip-analysis", action="store_true")
    ap.add_argument("--skip-rag", action="store_true")
    args = ap.parse_args()

    _guard_paths()
    api_key = json.loads(CONFIG.read_text(encoding="utf-8"))["GOOGLE_API_KEY"]
    sys.path.insert(0, str(REPO_ROOT))

    import google.generativeai as genai_legacy
    genai_legacy.configure(api_key=api_key)  # 운영 앱과 동일하게 구 SDK 전역 키 설정

    if args.impl == "legacy":
        ns = load_legacy(ANALYSIS_NAMES, db_path=TEST_DB, config_path=CONFIG)
        analyze_fn = lambda t, k: ns.analyze_with_gemini(t, k)  # noqa: E731 — 운영 기본 경로
    else:
        from backend.services import analysis as svc
        # 신규 Worker의 실제 호출 경로 (pipeline → analysis.run_analysis, 기본 옵션 flash-lite)
        analyze_fn = lambda t, k: svc.run_analysis(t, k, "flash-lite")  # noqa: E731

    import rag_agent
    out_dir = REPO_ROOT / "data" / "baseline" / args.label
    out_dir.mkdir(parents=True, exist_ok=True)

    analysis = [] if args.skip_analysis else run_analysis(analyze_fn, api_key, args.runs, out_dir)
    rag = [] if args.skip_rag else run_rag(rag_agent.RAGAgent, rag_agent, api_key, out_dir, stream=args.impl == "new")
    (out_dir / "analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = summarize(analysis, rag)
    sdir = REPO_ROOT / "docs" / "migration" / "baseline"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / f"{args.label}_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
