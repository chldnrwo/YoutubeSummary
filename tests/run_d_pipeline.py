"""
Insight Pipeline - D안: 주제별 분할 리포트 생성 파이프라인 (Topic-wise Split Generation)

[핵심 특징]
1. 저장된 C2 결과(c_test_complete_*.json)를 100% 재사용하여 C1 API 재호출 없음 (비용 절감)
2. C2 데이터에 고유 ID(M01~M25, E01~E16, A01~A11, S01~S07)를 부여하여 추적성 확보
3. C2 데이터를 3개 독립 주제로 분할하여 주제별로 Gemini 3.1 Flash-Lite를 개별 호출 (D3-1, D3-2, D3-3)
4. 생성된 주제별 심층 리포트를 Python(D4)으로 통합 (D3 상세 분석은 100% 보존, 삭제/요약 없음)
5. D5에서 Executive Summary 및 Strategic Takeaways만 생성하여 결합
6. [본문 정보 보존율]과 [부록 정보 보존율]을 엄격히 분리하여 평가 (부록으로 본문 100% 처리 금지)
7. C1 evidence_quote 미확인 6건 별도 표시 및 검증 상태 추적
8. C안 대비 D안의 정보 보존율, 수치 누락율, 환각 여부 정밀 비교
"""

import os
import sys
import json
import time
import re
import sqlite3
import argparse
from pathlib import Path
from datetime import datetime

BASE_PATH = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_PATH))

import google.generativeai as genai
from tests.ab_test_pipeline import (
    load_api_key,
    load_factsheet,
    calculate_cost,
    parse_llm_json,
    evaluate_report_quality_v2,
    MODEL_NAME,
    KRW_EXCHANGE_RATE,
    RESULTS_DIR
)

C_RESULT_FILE = RESULTS_DIR / "c_test_complete_20261120_114239_id1709.json"


# ============================================================
# C2 데이터 ID 부여 및 주제별 분류 함수
# ============================================================

def tag_and_cluster_c2_data(c2_data: dict, unverified_quotes: list = None) -> tuple[dict, dict]:
    """
    C2 데이터의 각 항목에 고유 ID를 부여하고 3대 주제 클러스터로 분류합니다.
    - 주제 1: 국내 증시 기술적 분석 & 주요 종목 (코스피, 코스닥, 삼성전자, SK하이닉스 등)
    - 주제 2: 신흥국 위기론 & 양털깎기 부채 사이클 (인도네시아, 태국, 유동성 회수, IMF 비교)
    - 주제 3: 글로벌 매크로 환경 (금리 인상, 원달러 환율, 엔화, 금 원자재)
    """
    unverified_names = set()
    if unverified_quotes:
        for u in unverified_quotes:
            unverified_names.add(u.get("name", ""))
            
    # 1. 고유 ID 부여 및 검증 상태 태깅
    tagged_metrics = []
    for i, m in enumerate(c2_data.get("quantitative_data", [])):
        m_copy = dict(m)
        m_copy["id"] = f"M{i+1:02d}"
        m_copy["verified"] = m.get("metric_name") not in unverified_names
        tagged_metrics.append(m_copy)
        
    tagged_entities = []
    for i, e in enumerate(c2_data.get("entities", [])):
        e_copy = dict(e)
        e_copy["id"] = f"E{i+1:02d}"
        e_copy["verified"] = e.get("name") not in unverified_names
        tagged_entities.append(e_copy)
        
    tagged_arguments = []
    for i, a in enumerate(c2_data.get("arguments_and_causality", [])):
        a_copy = dict(a)
        a_copy["id"] = f"A{i+1:02d}"
        a_copy["verified"] = a.get("claim") not in unverified_names
        tagged_arguments.append(a_copy)
        
    tagged_strategies = []
    for i, s in enumerate(c2_data.get("investment_strategies_and_triggers", [])):
        s_copy = dict(s)
        s_copy["id"] = f"S{i+1:02d}"
        s_copy["verified"] = s.get("target") not in unverified_names
        tagged_strategies.append(s_copy)
        
    tagged_all = {
        "metrics": tagged_metrics,
        "entities": tagged_entities,
        "arguments": tagged_arguments,
        "strategies": tagged_strategies
    }
    
    # 2. 3대 주제별 분할 매핑
    t1_metric_ids = {"M01", "M02", "M03", "M04", "M05", "M07", "M08", "M09", "M10", "M11", "M19", "M20", "M21"}
    t1_entity_names = {"SK하이닉스", "삼성전자", "한화오션", "삼성전기", "두산에너빌리티", "LS증권", "금원 특사경"}
    t1_arg_ids = {"A01", "A03", "A04"}
    t1_strat_ids = {"S01", "S03", "S04", "S05", "S06"}
    
    t2_metric_ids = {"M12", "M13", "M14", "M15", "M24", "M25"}
    t2_entity_names = {"이하손(이아손)", "메데이아", "필리프 선량공", "케빈 워시"}
    t2_arg_ids = {"A05", "A10", "A11"}
    t2_strat_ids = {"S07"}
    
    t3_metric_ids = {"M06", "M16", "M17", "M18", "M22", "M23"}
    t3_entity_names = {"신현송", "닉 티미라우스", "마크 카니", "KB금융, 신한지주", "비트코인", "메타(Meta)", "국민연금"}
    t3_arg_ids = {"A02", "A06", "A07", "A08", "A09"}
    t3_strat_ids = {"S02"}
    
    clusters = {
        "topic_1": {
            "title": "국내 증시 기술적 진단 및 주요 종목별 펀더멘털 분석",
            "scope": "코스피/코스닥 이동평균선 및 지수 낙폭, 삼성전자/SK하이닉스/삼성전기 등 대형주 주가 및 실적 이슈",
            "metrics": [m for m in tagged_metrics if m["id"] in t1_metric_ids],
            "entities": [e for e in tagged_entities if any(n in e["name"] for n in t1_entity_names)],
            "arguments": [a for a in tagged_arguments if a["id"] in t1_arg_ids],
            "strategies": [s for s in tagged_strategies if s["id"] in t1_strat_ids]
        },
        "topic_2": {
            "title": "신흥국 경제 위기 징후와 글로벌 '양털깎기(Debt Cycle)' 시나리오",
            "scope": "인도네시아/태국 통화 급락 및 주가 폭락, 선진국의 유동성 회수 역사적 위기(82, 94, 97, 2008), 한국 경제 체력 비교",
            "metrics": [m for m in tagged_metrics if m["id"] in t2_metric_ids],
            "entities": [e for e in tagged_entities if any(n in e["name"] for n in t2_entity_names)],
            "arguments": [a for a in tagged_arguments if a["id"] in t2_arg_ids],
            "strategies": [s for s in tagged_strategies if s["id"] in t2_strat_ids]
        },
        "topic_3": {
            "title": "글로벌 매크로 환경: 금리 인상 선반영, 환율 역설 및 원자재 시장",
            "scope": "한국은행/연준 금리 정책, 원달러 환율과 외인 헤지 청산 역설, 엔화 161엔 약세와 145엔 전환 영향, 골드 가격 급등락",
            "metrics": [m for m in tagged_metrics if m["id"] in t3_metric_ids],
            "entities": [e for e in tagged_entities if any(n in e["name"] for n in t3_entity_names)],
            "arguments": [a for a in tagged_arguments if a["id"] in t3_arg_ids],
            "strategies": [s for s in tagged_strategies if s["id"] in t3_strat_ids]
        }
    }
    
    return tagged_all, clusters


# ============================================================
# 프롬프트 정의: D3 (주제별 심층 리포트) & D5 (총괄 및 레퍼런스)
# ============================================================

D3_TOPIC_SECTION_PROMPT = """당신은 특정 경제/투자 주제만을 깊이 있게 파고드는 '섹터 전문 수석 이코노미스트'입니다.

당신에게는 전체 영상 중 **하나의 특정 주제에 속한 정밀 팩트 데이터(수치, 엔터티, 주장, 인과관계)**가 주어집니다.
당신의 임무는 주어진 팩트 데이터를 바탕으로, **해당 주제에 대해 어떠한 수치도 누락하지 않는 완벽한 심층 분석 챕터(Chapter)**를 작성하는 것입니다.

═══════════════════════════════════════
[절대 규칙: 할당된 팩트 100% 보존 & Zero Hallucination]
═══════════════════════════════════════
1. **수치 100% 필수 인용**: 주어진 데이터의 `metrics` 목록에 있는 모든 수치(value)와 지표명(metric_name)을 본문 서술 속에 반드시 녹여내십시오. (절대 생략 금지)
2. **인과관계와 맥락 상술**: 왜 그 수치가 발생했는지, 배경과 메커니즘, 주장을 충분한 분량으로 설명하십시오.
3. **환각 엄금**: 주어진 데이터에 없는 새로운 수치나 기업명을 임의로 지어내지 마십시오.
4. **미확인 사실 주의**: `verified: false`로 표시된 항목은 확정된 사실이 아닌 "일부 의견에 따르면", "잠재적 주장으로" 등 신중한 어조로 기술하십시오.
5. **분량**: bullet 2~3개로 끝내지 말고, 각 하위 논점마다 풍부한 단락(Paragraph)으로 서술하십시오.

[작성 포맷]
반드시 다음 마크다운 구조로만 작성하십시오:

### [주제 제목]
- **배경 및 현황**: ...
- **핵심 데이터 및 통계**: (할당된 수치를 빠짐없이 기재하고 그 의미를 해석)
- **핵심 주장 및 인과관계 메커니즘**: (누가 무엇을 주장했으며, 원인->과정->결과 논리 설명)
- **상반된 관점 및 잠재 리스크**: ...
- **💡 Actionable Insight**: (해당 주제에 특화된 실전 투자/대응 시사점)
"""


D5_EXECUTIVE_SUMMARY_PROMPT = """당신은 심층 리포트의 서두와 결말을 총괄 집필하는 '수석 인텔리전스 에디터'입니다.

당신에게는 앞서 작성된 **3대 주제별 심층 분석 결과**와 **전체 핵심 수치 목록**이 주어집니다.
⚠️ 주의: D3에서 작성된 심층 분석 본문은 이미 완성되어 보존되므로 이를 요약하거나 다시 쓰지 마십시오.
오직 리포트의 서두(Part 1)와 결미(Part 3)만 작성하십시오.

1. **Executive Summary (Part 1)**: 전체 내용을 관통하는 5~8개의 핵심 결론 (가장 중요한 수치와 결론 포함)
2. **Strategic Takeaways & Risk Monitoring (Part 3)**: 종합 투자 전략, 판단 변경 조건(트리거), 모니터링 체크리스트
3. **리포트 제목(title)** 및 **카테고리(category)**

[Output Format]
반드시 아래 JSON 형식으로만 응답하십시오. 코드 블록(```) 없이 순수 JSON만 출력하십시오:
{
  "title": "내용을 관통하는 통찰력 있는 매력적인 제목",
  "category": "경제",
  "executive_summary": "마크다운 형식의 Part 1: Executive Summary 본문",
  "strategic_takeaways": "마크다운 형식의 Part 3: Strategic Takeaways & Risk Monitoring 본문"
}
"""


# ============================================================
# 정보 보존율 추적 평가 함수 (본문 vs 부록 엄격 분리)
# ============================================================

def track_id_preservation_detailed(tagged_all: dict, body_text: str, appendix_text: str = "") -> dict:
    """
    C2의 각 고유 ID별로:
    1) 본문(Deep Analysis) 서술 내 실제 반영률 ("본문 보존율")
    2) 부록 표 포함 총괄 반영률 ("부록 포함 총괄 보존율")
    을 엄격히 분리하여 측정합니다.
    """
    metrics = tagged_all["metrics"]
    entities = tagged_all["entities"]
    arguments = tagged_all["arguments"]
    strategies = tagged_all["strategies"]
    
    # 1. 수치 추적 (본문 vs 부록)
    body_preserved_m = []
    body_missing_m = []
    
    for m in metrics:
        val = str(m.get("value", "")).replace(',', '').strip()
        # 본문(body_text)에서 실제 언급되었는지 확인
        if val and (val in body_text or val.replace('%', '') in body_text):
            body_preserved_m.append(m)
        else:
            body_missing_m.append(m)
            
    # 2. 엔터티 추적 (본문)
    body_preserved_e = []
    body_missing_e = []
    for e in entities:
        name = str(e.get("name", "")).strip()
        short_name = name.split('(')[0].split('/')[0].strip()
        if short_name and (short_name in body_text):
            body_preserved_e.append(e)
        else:
            body_missing_e.append(e)
            
    # 3. 주장 추적 (본문)
    body_preserved_a = []
    body_missing_a = []
    for a in arguments:
        claim = a.get("claim", "")
        words = [w for w in re.split(r'\s+', claim) if len(w) >= 2]
        match_count = sum(1 for w in words if w in body_text)
        if match_count >= max(2, len(words) // 2):
            body_preserved_a.append(a)
        else:
            body_missing_a.append(a)
            
    # 4. 부록 포함 총괄 추적 (full_text = body + appendix)
    full_text = body_text + "\n" + appendix_text
    total_preserved_m = [m for m in metrics if str(m.get("value", "")).replace(',', '').strip() in full_text]
    
    body_m_ratio = round((len(body_preserved_m) / max(1, len(metrics))) * 100, 1)
    body_e_ratio = round((len(body_preserved_e) / max(1, len(entities))) * 100, 1)
    body_a_ratio = round((len(body_preserved_a) / max(1, len(arguments))) * 100, 1)
    total_m_ratio = round((len(total_preserved_m) / max(1, len(metrics))) * 100, 1)
    
    return {
        "body_metrics_preservation": {
            "total": len(metrics),
            "preserved": len(body_preserved_m),
            "missing": len(body_missing_m),
            "ratio_pct": body_m_ratio,
            "preserved_ids": [m["id"] for m in body_preserved_m],
            "missing_ids": [m["id"] for m in body_missing_m],
            "missing_samples": [f"[{m['id']}] {m['metric_name']}: {m['value']}" for m in body_missing_m[:5]]
        },
        "body_entities_preservation": {
            "total": len(entities),
            "preserved": len(body_preserved_e),
            "missing": len(body_missing_e),
            "ratio_pct": body_e_ratio,
            "missing_samples": [f"[{e['id']}] {e['name']}" for e in body_missing_e[:5]]
        },
        "body_arguments_preservation": {
            "total": len(arguments),
            "preserved": len(body_preserved_a),
            "missing": len(body_missing_a),
            "ratio_pct": body_a_ratio,
            "missing_samples": [f"[{a['id']}] {a['claim'][:40]}..." for a in body_missing_a[:5]]
        },
        "appendix_total_metrics_preservation": {
            "total": len(metrics),
            "preserved": len(total_preserved_m),
            "ratio_pct": total_m_ratio
        }
    }


def generate_verified_facts_reference_table(tagged_all: dict, tracked_result: dict) -> str:
    """본문에서 누락되었거나 축약된 팩트를 보존하기 위한 '검증된 팩트 레퍼런스 표' 마크다운 생성"""
    missing_ids = set(tracked_result["body_metrics_preservation"]["missing_ids"])
    
    md = "\n\n---\n\n## 📋 [부록] 원본 팩트 및 수치 레퍼런스 색인 (Fact Verification Index)\n\n"
    md += "> *본문 서술에서 제외되었거나 축약된 수치를 포함하여 C1/C2에서 정밀 추출된 원본 팩트 전체를 보존합니다.*\n\n"
    md += "| ID | 구분 | 지표/항목명 | 수치/내용 | 본문 서술 반영 | 원문 검증 상태 | 원문 인용 근거 (Evidence Quote) |\n"
    md += "|---|---|---|---|:---:|:---:|---|\n"
    
    for m in tagged_all["metrics"]:
        is_in = "✅ 본문 반영" if m["id"] not in missing_ids else "📌 부록 보존"
        v_status = "🟢 원문 일치" if m.get("verified", True) else "⚠️ 부분/미확인"
        quote = m.get("evidence_quote", "N/A")
        if len(quote) > 60:
            quote = quote[:60] + "..."
        md += f"| `{m['id']}` | 수치 | {m.get('metric_name', '')} | **{m.get('value', '')}** | {is_in} | {v_status} | *\"{quote}\"* |\n"
        
    return md


# ============================================================
# 메인 D안 파이프라인 실행 엔진
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="Insight Pipeline: D안 (주제별 분할 리포트 생성 파이프라인)")
    parser.add_argument("--dry-run", action="store_true", help="실제 API 호출 없이 견적만 확인")
    args = parser.parse_args()
    
    print("=" * 65)
    print("🚀 Insight Pipeline — D안: 주제별 분할 리포트 생성 실제 API 테스트")
    print(f"📌 대상 모델: {MODEL_NAME}")
    print(f"💰 요금 기준: 입력 $0.25/1M, 출력 $1.50/1M (환율: {KRW_EXCHANGE_RATE}원)")
    print("=" * 65)
    
    # 1. 저장된 C안 결과 로드
    if not C_RESULT_FILE.exists():
        raise FileNotFoundError(f"C안 결과 파일({C_RESULT_FILE})이 존재하지 않습니다.")
    with open(C_RESULT_FILE, "r", encoding="utf-8") as f:
        c_full_data = json.load(f)
        
    vinfo = c_full_data["video_info"]
    c2_data = c_full_data["result_c"]["merged_extracted_data"]
    transcript = vinfo["transcript"]
    unverified_samples = c_full_data["result_c"].get("evidence_quote_verification", {}).get("hallucinated_samples", [])
    
    tagged_all, clusters = tag_and_cluster_c2_data(c2_data, unverified_samples)
    
    print(f"✅ 저장된 C2 데이터 로드 성공 (ID {vinfo['id']} — {vinfo['title'][:40]}...)")
    print(f"  - C2 원본: 수치 {len(tagged_all['metrics'])}건, 고유명사 {len(tagged_all['entities'])}건, 주장 {len(tagged_all['arguments'])}건")
    print(f"  - 원문 미확인 6건 별도 태깅 완료")
    print(f"  - 3대 독립 주제 클러스터 분할 완료")
    
    api_key = load_api_key()
    factsheet = load_factsheet()
    genai.configure(api_key=api_key)
    
    total_start = time.time()
    call_records = []
    
    # ----------------------------------------------------
    # D3: 3개 주제별 심층 리포트 개별 생성 (총 3회 API 호출)
    # ----------------------------------------------------
    print("\n--- [D3] 주제별 분할 심층 리포트 생성 API 호출 (총 3회) ---")
    topic_reports = {}
    d3_retention_per_topic = {}
    
    d3_model = genai.GenerativeModel(
        model_name=MODEL_NAME,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=65536,
        ),
        system_instruction=D3_TOPIC_SECTION_PROMPT
    )
    
    for tid, cinfo in clusters.items():
        print(f"  ▶ [D3 - {tid}] '{cinfo['title'][:30]}...' 생성 중...")
        cluster_json_str = json.dumps(cinfo, ensure_ascii=False, indent=2)
        prompt = f"다음은 '{cinfo['title']}' 주제에 배정된 핵심 팩트 데이터입니다. 이 데이터 안의 모든 수치({len(cinfo['metrics'])}개)와 인과관계를 절대 생략하지 말고 풍부한 심층 분석 챕터를 작성하십시오.\n\n[배정 팩트 데이터]:\n{cluster_json_str}"
        
        t_start = time.time()
        resp = d3_model.generate_content(prompt)
        t_elapsed = round(time.time() - t_start, 2)
        
        u = getattr(resp, "usage_metadata", None)
        p_tok = getattr(u, "prompt_token_count", 0) if u else 0
        c_tok = getattr(u, "candidates_token_count", 0) if u else 0
        fin = str(resp.candidates[0].finish_reason) if resp.candidates else "UNKNOWN"
        r_text = resp.text.strip() if resp.text else ""
        
        # 해당 주제 수치 보존율 측정
        assigned_m = cinfo["metrics"]
        pres_m = [m for m in assigned_m if str(m["value"]).replace(',', '').strip() in r_text]
        d3_retention_per_topic[tid] = {
            "assigned": len(assigned_m),
            "preserved": len(pres_m),
            "ratio_pct": round((len(pres_m) / max(1, len(assigned_m))) * 100, 1)
        }
        
        print(f"    └ {tid} 완료: Prompt {p_tok:,} | Output {c_tok:,} | Finish: {fin} | Time: {t_elapsed}s | 분량: {len(r_text):,}자 | 수치 보존: {len(pres_m)}/{len(assigned_m)}개 ({d3_retention_per_topic[tid]['ratio_pct']}%)")
        
        topic_reports[tid] = r_text
        call_records.append({
            "step": f"D3_{tid}",
            "prompt_tokens": p_tok,
            "candidates_tokens": c_tok,
            "finish_reason": fin,
            "elapsed_sec": t_elapsed,
            "char_len": len(r_text),
            "topic_metrics_retention": d3_retention_per_topic[tid]
        })
        
    # ----------------------------------------------------
    # D4: Python 레벨에서 3개 주제 리포트 병합 (D3 상세 분석 100% 보존)
    # ----------------------------------------------------
    print("\n--- [D4] Python 병합 Engine: 3개 주제 리포트 통합 (상세 분석 100% 보존) ---")
    combined_deep_analysis = "\n\n---\n\n".join([topic_reports[tid] for tid in ["topic_1", "topic_2", "topic_3"]])
    print(f"  ✅ D4 통합 심층 분석 본문 완성: 총 {len(combined_deep_analysis):,}자 (C3의 2,094자 대비 대폭 확장!)")
    
    # ----------------------------------------------------
    # D5: Executive Summary & Strategic Takeaways 총괄 생성 (1회 API 호출)
    # ----------------------------------------------------
    print("\n--- [D5] Executive Summary & 전략 총괄 생성 API 호출 (총 1회) ---")
    d5_model = genai.GenerativeModel(
        model_name=MODEL_NAME,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=65536,
        ),
        system_instruction=D5_EXECUTIVE_SUMMARY_PROMPT
    )
    
    d5_input = {
        "topics_overview": [cinfo["title"] for cinfo in clusters.values()],
        "deep_analysis_text": combined_deep_analysis[:4000],
        "key_metrics_summary": [f"{m['id']}: {m['metric_name']}={m['value']}" for m in tagged_all["metrics"]]
    }
    d5_prompt = f"다음은 영상의 3대 주제별 심층 분석 결과 요약과 전체 핵심 수치 목록입니다. 이를 바탕으로 최고 수준의 Executive Summary 및 Strategic Takeaways를 작성하여 JSON으로 반환하십시오.\n\n[통합 분석 데이터]:\n{json.dumps(d5_input, ensure_ascii=False, indent=2)}"
    
    d5_start = time.time()
    d5_resp = d5_model.generate_content(d5_prompt)
    d5_elapsed = round(time.time() - d5_start, 2)
    
    d5_u = getattr(d5_resp, "usage_metadata", None)
    d5_p_tok = getattr(d5_u, "prompt_token_count", 0) if d5_u else 0
    d5_c_tok = getattr(d5_u, "candidates_token_count", 0) if d5_u else 0
    d5_fin = str(d5_resp.candidates[0].finish_reason) if d5_resp.candidates else "UNKNOWN"
    d5_parsed, d5_ok, d5_err = parse_llm_json(d5_resp.text.strip())
    
    call_records.append({
        "step": "D5_SUMMARY",
        "prompt_tokens": d5_p_tok,
        "candidates_tokens": d5_c_tok,
        "finish_reason": d5_fin,
        "elapsed_sec": d5_elapsed,
        "char_len": len(d5_resp.text.strip())
    })
    
    print(f"  └ D5 완료: Prompt {d5_p_tok:,} | Output {d5_c_tok:,} | Finish: {d5_fin} | Time: {d5_elapsed}s")
    
    # ----------------------------------------------------
    # 최종 마스터 리포트 조립 및 본문 vs 부록 분리 평가
    # ----------------------------------------------------
    report_title = d5_parsed.get("title", vinfo["title"])
    report_category = d5_parsed.get("category", "경제")
    exec_summary = d5_parsed.get("executive_summary", "")
    strategic_takeaways = d5_parsed.get("strategic_takeaways", "")
    
    # [본문]: Part 1 (요약) + Part 2 (D3 주제별 심층분석 그대로 결합) + Part 3 (전략)
    final_body_analysis = f"{exec_summary}\n\n---\n\n# Part 2: Deep Analysis (주제별 심층 분석)\n\n{combined_deep_analysis}\n\n---\n\n{strategic_takeaways}"
    
    # [본문 정보 보존율 평가 (부록 제외)]
    tracked_preservation = track_id_preservation_detailed(tagged_all, final_body_analysis)
    
    # [부록]: 검증된 팩트 레퍼런스 색인표 생성
    ref_table = generate_verified_facts_reference_table(tagged_all, tracked_preservation)
    final_full_analysis_with_ref = final_body_analysis + ref_table
    
    total_elapsed_all = round(time.time() - total_start, 2)
    total_p_tok = sum(r["prompt_tokens"] for r in call_records)
    total_c_tok = sum(r["candidates_tokens"] for r in call_records)
    total_cost_info = calculate_cost(total_p_tok, total_c_tok)
    
    # v2 평가 엔진으로 본문 채점 (부록 제외 본문만을 엄격히 평가)
    test_keywords = [
        "양털깎기", "환율", "금리", "CAPEX", "52%", "39%", "10년물", "5.07%", 
        "1조", "팔로알토", "BofA", "반도체", "HBM", "용인", "청주", "평택", "유가", 
        "미국", "한국", "연준", "부채", "백찬규"
    ]
    eval_d = evaluate_report_quality_v2(transcript, final_body_analysis, test_keywords)
    
    # 결과 출력
    print("\n" + "=" * 65)
    print("🎉 D안 (주제별 분할 리포트 생성) 실제 API 테스트 완료!")
    print(f"  - 최종 본문 글자수: {len(final_body_analysis):,}자 (부록 포함 시 {len(final_full_analysis_with_ref):,}자)")
    print(f"  - 총 API 호출 횟수: 4회 (C1 API 재호출 없음)")
    print(f"  - 총 소요 시간: {total_elapsed_all}초")
    print(f"  - 총 토큰: {total_p_tok + total_c_tok:,} (입력 {total_p_tok:,} + 출력 {total_c_tok:,})")
    print(f"  - 총 비용: ${total_cost_info['total_cost_usd']} (약 {total_cost_info['total_cost_krw']}원)")
    print(f"  -------------------------------------------------------------")
    print(f"  ▶ [본문 순수 수치 보존율]: {tracked_preservation['body_metrics_preservation']['ratio_pct']}% ({tracked_preservation['body_metrics_preservation']['preserved']}/{tracked_preservation['body_metrics_preservation']['total']}개)  [C안: 40.0%]")
    print(f"  ▶ [부록 포함 총괄 수치 보존율]: {tracked_preservation['appendix_total_metrics_preservation']['ratio_pct']}% ({tracked_preservation['appendix_total_metrics_preservation']['preserved']}/{tracked_preservation['appendix_total_metrics_preservation']['total']}개)")
    print(f"  ▶ [본문 엔터티 보존율]: {tracked_preservation['body_entities_preservation']['ratio_pct']}% ({tracked_preservation['body_entities_preservation']['preserved']}/{tracked_preservation['body_entities_preservation']['total']}개)  [C안: 25.0%]")
    print(f"  ▶ [본문 주장 보존율]: {tracked_preservation['body_arguments_preservation']['ratio_pct']}% ({tracked_preservation['body_arguments_preservation']['preserved']}/{tracked_preservation['body_arguments_preservation']['total']}개)")
    print(f"  ▶ [v2 종합 품질 점수]: {eval_d['total_score_out_of_100']}점 (C안: 75.9점, A안: 65.8점)")
    print("=" * 65)
    
    # 파일 저장
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_json = RESULTS_DIR / f"d_test_actual_{timestamp}_id{vinfo['id']}.json"
    out_md = RESULTS_DIR / f"d_test_report_actual_{timestamp}_id{vinfo['id']}.md"
    
    save_obj = {
        "timestamp": timestamp,
        "video_info": vinfo,
        "d_pipeline_results": {
            "title": report_title,
            "category": report_category,
            "elapsed_sec": total_elapsed_all,
            "calls": call_records,
            "totals": {
                "prompt_tokens": total_p_tok,
                "candidates_tokens": total_c_tok,
                "total_tokens": total_p_tok + total_c_tok,
                "cost": total_cost_info
            },
            "tracked_preservation": tracked_preservation,
            "d3_retention_per_topic": d3_retention_per_topic,
            "eval_d": eval_d,
            "analysis_body_char_count": len(final_body_analysis),
            "analysis_total_char_count": len(final_full_analysis_with_ref),
            "final_body_analysis": final_body_analysis,
            "final_full_analysis_with_ref": final_full_analysis_with_ref,
            "unverified_samples": unverified_samples
        }
    }
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(save_obj, f, ensure_ascii=False, indent=2)
        
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(f"# D안 주제별 분할 리포트 최종 결과: {report_title}\n\n")
        f.write(final_full_analysis_with_ref)
        
    print(f"\n📄 JSON 결과 저장 완료: {out_json}")
    print(f"📊 Markdown 보고서 저장 완료: {out_md}")


if __name__ == "__main__":
    main()
