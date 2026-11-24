"""
Insight Pipeline - ID 1709 대상 C안(구간별 정보 추출 파이프라인) 단독 실행 및 A/B/C 통합 비교 스크립트

- A안/B안은 기존 저장된 테스트 결과(ab_test_20261120_111426_id1709.json)를 로드하여 API 재호출 없음
- C안만 신규 API 호출 진행
- C1 evidence_quote 원본 존재 여부 실시간 검증
- C2 병합 전후 손실 여부 확인
- C3 리포트의 C1/C2 정보 보존율 정밀 측정
- 새로운 v2 평가 엔진(고유 수치 실제 보존율 + 환각 탐지)으로 A/B/C 동일 기준 재채점
"""

import os
import sys
import json
import time
import re
import sqlite3
from pathlib import Path
from datetime import datetime

BASE_PATH = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_PATH))

import google.generativeai as genai
from tests.ab_test_prompts import (
    C1_CHUNK_EXTRACTION_SYSTEM_PROMPT,
    get_b2_report_generation_system_prompt
)
from tests.ab_test_pipeline import (
    load_api_key,
    load_factsheet,
    get_video_from_db,
    calculate_cost,
    parse_llm_json,
    chunk_transcript,
    merge_chunk_extractions,
    evaluate_report_quality_v2,
    extract_unique_numbers_and_metrics,
    MODEL_NAME,
    KRW_EXCHANGE_RATE,
    RESULTS_DIR
)

PREV_AB_RESULT_FILE = RESULTS_DIR / "ab_test_20261120_111426_id1709.json"


def verify_evidence_quotes(chunk_extractions: list[dict], original_transcript: str) -> dict:
    """C1에서 추출된 모든 evidence_quote가 원본 자막에 실제 존재하는지 정밀 검증"""
    total_quotes = 0
    exact_matches = 0
    partial_matches = 0
    not_found = []
    
    clean_orig = re.sub(r'\s+', ' ', original_transcript)
    
    for c in chunk_extractions:
        c_idx = c["chunk_idx"]
        data = c.get("data", {})
        
        # 수치, 엔터티, 논리, 전략의 evidence_quote 수집
        items_to_check = []
        for q in data.get("chunk_quantitative_data", []):
            items_to_check.append(("수치", q.get("metric_name", ""), q.get("evidence_quote", "")))
        for e in data.get("chunk_entities", []):
            items_to_check.append(("엔터티", e.get("name", ""), e.get("evidence_quote", "")))
        for a in data.get("chunk_arguments_and_logic", []):
            items_to_check.append(("주장", a.get("claim", ""), a.get("evidence_quote", "")))
        for s in data.get("chunk_actionable_points", []):
            items_to_check.append(("전략", s.get("target", ""), s.get("evidence_quote", "")))
            
        for itype, iname, quote in items_to_check:
            if not quote or len(quote.strip()) < 5:
                continue
            total_quotes += 1
            clean_q = re.sub(r'\s+', ' ', quote.strip())
            
            if clean_q in clean_orig:
                exact_matches += 1
            else:
                # 15자 이상 부분 일치 확인
                sub_len = min(20, len(clean_q))
                sub_q = clean_q[:sub_len]
                if sub_q in clean_orig:
                    partial_matches += 1
                else:
                    not_found.append({
                        "chunk": c_idx,
                        "type": itype,
                        "name": iname,
                        "quote": clean_q[:60] + "..."
                    })
                    
    accuracy_pct = round(((exact_matches + partial_matches) / max(1, total_quotes)) * 100, 1)
    
    return {
        "total_quotes_checked": total_quotes,
        "exact_matches": exact_matches,
        "partial_matches": partial_matches,
        "not_found_count": len(not_found),
        "accuracy_pct": accuracy_pct,
        "hallucinated_samples": not_found[:5]
    }


def measure_c2_to_c3_preservation(merged_data: dict, c3_analysis_text: str) -> dict:
    """C2 병합 데이터의 수치와 고유명사가 C3 리포트에 실제로 얼마나 보존되었는지 측정"""
    metrics = merged_data.get("quantitative_data", [])
    entities = merged_data.get("entities", [])
    
    # 1. 수치 값 보존 여부
    preserved_metrics = []
    missing_metrics = []
    for m in metrics:
        val = str(m.get("value", "")).replace(',', '').strip()
        name = str(m.get("metric_name", "")).strip()
        # 값 또는 이름이 리포트 텍스트에 포함되어 있는지 검사
        if val and (val in c3_analysis_text or val.replace('%', '') in c3_analysis_text):
            preserved_metrics.append(m)
        else:
            missing_metrics.append(m)
            
    # 2. 엔터티 이름 보존 여부
    preserved_entities = []
    missing_entities = []
    for e in entities:
        name = str(e.get("name", "")).strip()
        if name and (name in c3_analysis_text or name.split('(')[0].strip() in c3_analysis_text):
            preserved_entities.append(e)
        else:
            missing_entities.append(e)
            
    metric_retention_pct = round((len(preserved_metrics) / max(1, len(metrics))) * 100, 1)
    entity_retention_pct = round((len(preserved_entities) / max(1, len(entities))) * 100, 1)
    
    return {
        "total_c2_metrics": len(metrics),
        "preserved_c2_metrics_in_c3": len(preserved_metrics),
        "missing_c2_metrics_in_c3": len(missing_metrics),
        "metric_retention_pct": metric_retention_pct,
        "total_c2_entities": len(entities),
        "preserved_c2_entities_in_c3": len(preserved_entities),
        "missing_c2_entities_in_c3": len(missing_entities),
        "entity_retention_pct": entity_retention_pct,
        "missing_metric_samples": [f"{m.get('metric_name')}: {m.get('value')}" for m in missing_metrics[:5]],
        "missing_entity_samples": [e.get('name') for e in missing_entities[:5]]
    }


def main():
    print("=" * 65)
    print("🚀 ID 1709 대상 C안(구간별 정보 추출) 단독 테스트 및 A/B/C 비교")
    print("📌 기존 A/B 결과는 저장된 파일에서 로드 (API 재호출 없음)")
    print("📌 C안만 신규 API 호출 진행")
    print("=" * 65)
    
    # 1. 기존 A/B 결과 로드
    if not PREV_AB_RESULT_FILE.exists():
        raise FileNotFoundError(f"기존 A/B 결과 파일({PREV_AB_RESULT_FILE})이 없습니다.")
    with open(PREV_AB_RESULT_FILE, "r", encoding="utf-8") as f:
        prev_data = json.load(f)
    print(f"✅ 기존 A/B 테스트 결과 로드 성공 (일시: {prev_data.get('timestamp')})")
    
    res_a = prev_data["result_a"]
    res_b = prev_data["result_b"]
    vinfo = prev_data["video_info"]
    transcript = vinfo["transcript"]
    
    # 2. C안 실행 준비
    api_key = load_api_key()
    factsheet = load_factsheet()
    genai.configure(api_key=api_key)
    
    # 자막 분할 (약 11,000자 단위 + 800자 overlap)
    chunks = chunk_transcript(transcript, target_chunk_size=11000, overlap=800)
    print(f"\n[C안 실행 준비] 자막 분할: 총 {len(chunks)}개 구간")
    for c in chunks:
        print(f"  - 구간 {c['chunk_idx']}/{len(chunks)}: {c['start_char']:,} ~ {c['end_char']:,}자 (길이: {len(c['text']):,}자)")
        
    # ----------------------------------------------------
    # C1: 구간별 정밀 정보 추출 (API 호출)
    # ----------------------------------------------------
    print("\n--- [C1] 구간별 정밀 정보 추출 API 호출 시작 ---")
    c1_model = genai.GenerativeModel(
        model_name=MODEL_NAME,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=65536,
        ),
        system_instruction=C1_CHUNK_EXTRACTION_SYSTEM_PROMPT
    )
    
    chunk_results = []
    c1_tot_prompt = 0
    c1_tot_cands = 0
    c1_tot_thoughts = 0
    c1_start_all = time.time()
    
    chunk_stats = []
    
    for c in chunks:
        c_idx = c["chunk_idx"]
        tot = c["total_chunks"]
        c_text = c["text"]
        print(f"  ▶ [C1 - 구간 {c_idx}/{tot}] 호출 중 ({len(c_text):,}자)...")
        
        prompt = f"다음은 영상 자막의 {c_idx}번째 구간(전체 {tot}구간 중)입니다. 이 구간 안의 모든 구체적인 수치, 핵심 데이터, 고유명사, 주장, 인과관계를 원문 인용(evidence_quote)과 함께 남김없이 JSON으로 추출하십시오.\n\n[구간 자막]:\n{c_text}"
        
        c_start = time.time()
        c_resp = c1_model.generate_content(prompt)
        c_elapsed = round(time.time() - c_start, 2)
        
        u = getattr(c_resp, "usage_metadata", None)
        p_tok = getattr(u, "prompt_token_count", 0) if u else 0
        c_tok = getattr(u, "candidates_token_count", 0) if u else 0
        th_tok = getattr(u, "thoughts_token_count", 0) or getattr(u, "thinking_token_count", 0) or 0
        fin = str(c_resp.candidates[0].finish_reason) if c_resp.candidates else "UNKNOWN"
        
        c1_tot_prompt += p_tok
        c1_tot_cands += c_tok
        c1_tot_thoughts += th_tok
        
        r_text = c_resp.text.strip() if c_resp.text else ""
        p_json, p_ok, p_err = parse_llm_json(r_text)
        
        m_cnt = len(p_json.get("chunk_quantitative_data", [])) if p_ok else 0
        e_cnt = len(p_json.get("chunk_entities", [])) if p_ok else 0
        a_cnt = len(p_json.get("chunk_arguments_and_logic", [])) if p_ok else 0
        s_cnt = len(p_json.get("chunk_actionable_points", [])) if p_ok else 0
        
        print(f"    └ 구간 {c_idx} 완료: Prompt {p_tok:,} | Output {c_tok:,} | Finish: {fin} | Time: {c_elapsed}s")
        print(f"      추출량: 수치 {m_cnt}건, 고유명사 {e_cnt}건, 주장/인과 {a_cnt}건, 전략 {s_cnt}건")
        
        chunk_stats.append({
            "chunk_idx": c_idx,
            "char_len": len(c_text),
            "tokens": {"prompt": p_tok, "candidates": c_tok, "thoughts": th_tok},
            "elapsed_sec": c_elapsed,
            "finish_reason": fin,
            "counts": {"metrics": m_cnt, "entities": e_cnt, "arguments": a_cnt, "strategies": s_cnt}
        })
        
        chunk_results.append({
            "chunk_idx": c_idx,
            "char_range": [c["start_char"], c["end_char"]],
            "tokens": {"prompt": p_tok, "candidates": c_tok, "thoughts": th_tok},
            "elapsed_sec": c_elapsed,
            "finish_reason": fin,
            "data": p_json if p_ok else {"raw": r_text}
        })
        
    c1_elapsed_all = round(time.time() - c1_start_all, 2)
    c1_cost = calculate_cost(c1_tot_prompt, c1_tot_cands)
    
    # C1 Evidence Quote 원문 실존 여부 검증
    quote_eval = verify_evidence_quotes(chunk_results, transcript)
    print(f"\n[C1 원문 인용 검증 결과]")
    print(f"  - 검증 대상 Quote: 총 {quote_eval['total_quotes_checked']}개")
    print(f"  - 완전 일치: {quote_eval['exact_matches']}개 | 부분 일치: {quote_eval['partial_matches']}개")
    print(f"  - 원문 실존 정확도: {quote_eval['accuracy_pct']}% (미확인: {quote_eval['not_found_count']}개)")
    
    # ----------------------------------------------------
    # C2: 데이터 병합 및 정제
    # ----------------------------------------------------
    print("\n--- [C2] 구간별 추출 데이터 병합 및 정제 (파이썬 내부 처리) ---")
    raw_sum_metrics = sum(cs["counts"]["metrics"] for cs in chunk_stats)
    raw_sum_entities = sum(cs["counts"]["entities"] for cs in chunk_stats)
    raw_sum_arguments = sum(cs["counts"]["arguments"] for cs in chunk_stats)
    raw_sum_strategies = sum(cs["counts"]["strategies"] for cs in chunk_stats)
    
    merged_data = merge_chunk_extractions(chunk_results)
    tot_counts = merged_data["total_extracted_counts"]
    
    print(f"  - 단순 합계(중복 포함): 수치 {raw_sum_metrics}건, 고유명사 {raw_sum_entities}건, 주장 {raw_sum_arguments}건, 전략 {raw_sum_strategies}건")
    print(f"  - 병합 완료(중복 제거 후): 고유 수치 {tot_counts['metrics']}건, 고유명사 {tot_counts['entities']}건, 주장 {tot_counts['arguments']}건, 전략 {tot_counts['strategies']}건")
    print(f"  - 중복 정제율: 수치 {round((1 - tot_counts['metrics']/max(1, raw_sum_metrics))*100, 1)}%, 고유명사 {round((1 - tot_counts['entities']/max(1, raw_sum_entities))*100, 1)}%")
    
    # ----------------------------------------------------
    # C3: 심층 리포트 생성 (API 호출)
    # ----------------------------------------------------
    print("\n--- [C3] REPORT_GENERATION API 호출 시작 ---")
    c3_system = get_b2_report_generation_system_prompt(factsheet)
    c3_model = genai.GenerativeModel(
        model_name=MODEL_NAME,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=65536,
        ),
        system_instruction=c3_system
    )
    
    merged_input_str = json.dumps(merged_data, ensure_ascii=False, indent=2)
    c3_prompt = f"다음은 영상 전체의 구간별 정밀 추출을 통해 병합된 방대한 핵심 데이터와 주장입니다. 이 정량 수치와 인과관계를 빠짐없이 보존하여 최고 수준의 심층 마스터 리포트를 작성하십시오.\n\n[병합 추출 데이터]:\n{merged_input_str}"
    
    c3_start = time.time()
    c3_resp = c3_model.generate_content(c3_prompt)
    c3_elapsed = round(time.time() - c3_start, 2)
    
    c3_u = getattr(c3_resp, "usage_metadata", None)
    c3_prompt_tokens = getattr(c3_u, "prompt_token_count", 0) if c3_u else 0
    c3_candidates_tokens = getattr(c3_u, "candidates_token_count", 0) if c3_u else 0
    c3_thoughts = getattr(c3_u, "thoughts_token_count", 0) or getattr(c3_u, "thinking_token_count", 0) or 0
    c3_finish = str(c3_resp.candidates[0].finish_reason) if c3_resp.candidates else "UNKNOWN"
    c3_text = c3_resp.text.strip() if c3_resp.text else ""
    c3_parsed, c3_ok, c3_err = parse_llm_json(c3_text)
    c3_cost = calculate_cost(c3_prompt_tokens, c3_candidates_tokens)
    final_analysis = c3_parsed.get("analysis", c3_text) if c3_ok else c3_text
    
    total_elapsed = round(c1_elapsed_all + c3_elapsed, 2)
    total_prompt_tokens = c1_tot_prompt + c3_prompt_tokens
    total_candidates_tokens = c1_tot_cands + c3_candidates_tokens
    total_cost_usd = round(c1_cost["total_cost_usd"] + c3_cost["total_cost_usd"], 6)
    total_cost_krw = round(total_cost_usd * KRW_EXCHANGE_RATE, 2)
    
    print(f"[C3] 완료: Prompt {c3_prompt_tokens:,} | Output {c3_candidates_tokens:,} | Finish: {c3_finish} | Time: {c3_elapsed}s | Analysis: {len(final_analysis):,}자 | Cost: ${c3_cost['total_cost_usd']}")
    print(f"[C안 합계] 총 호출: {len(chunks)+1}회 | 총 토큰: {total_prompt_tokens + total_candidates_tokens:,} | 시간: {total_elapsed}s | 총 비용: ${total_cost_usd} (약 {total_cost_krw}원)")
    
    # ----------------------------------------------------
    # C2 -> C3 정보 보존율 정밀 측정
    # ----------------------------------------------------
    c2_to_c3_eval = measure_c2_to_c3_preservation(merged_data, final_analysis)
    print("\n[C2 ➔ C3 정보 보존율 측정]")
    print(f"  - C2 고유 수치 {c2_to_c3_eval['total_c2_metrics']}개 중 C3 보존: {c2_to_c3_eval['preserved_c2_metrics_in_c3']}개 ({c2_to_c3_eval['metric_retention_pct']}%)")
    print(f"  - C2 엔터티 {c2_to_c3_eval['total_c2_entities']}개 중 C3 보존: {c2_to_c3_eval['preserved_c2_entities_in_c3']}개 ({c2_to_c3_eval['entity_retention_pct']}%)")
    
    # ----------------------------------------------------
    # A / B / C 3자 공통 평가 (새로운 v2 정밀 평가 엔진)
    # ----------------------------------------------------
    test_keywords = [
        "양털깎기", "환율", "금리", "CAPEX", "52%", "39%", "10년물", "5.07%", 
        "1조", "팔로알토", "BofA", "반도체", "HBM", "용인", "청주", "평택", "유가", 
        "미국", "한국", "연준", "부채", "백찬규"
    ]
    eval_a = evaluate_report_quality_v2(transcript, res_a["analysis_text"], test_keywords)
    eval_b = evaluate_report_quality_v2(transcript, res_b["final_analysis_text"], test_keywords)
    eval_c = evaluate_report_quality_v2(transcript, final_analysis, test_keywords)
    
    # C안 결과 객체 조립
    res_c = {
        "method": "C_CHUNKED_TWO_STEP",
        "model": MODEL_NAME,
        "elapsed_time_sec": total_elapsed,
        "chunks_count": len(chunks),
        "chunk_stats": chunk_stats,
        "chunk_extractions": chunk_results,
        "merged_extracted_data": merged_data,
        "evidence_quote_verification": quote_eval,
        "c2_to_c3_preservation": c2_to_c3_eval,
        "step1_c1_totals": {
            "prompt_tokens": c1_tot_prompt,
            "candidates_tokens": c1_tot_cands,
            "thoughts_tokens": c1_tot_thoughts,
            "elapsed_sec": c1_elapsed_all,
            "cost": c1_cost
        },
        "step3_c3_report": {
            "elapsed_sec": c3_elapsed,
            "tokens": {"prompt": c3_prompt_tokens, "candidates": c3_candidates_tokens, "thoughts": c3_thoughts},
            "finish_reason": c3_finish,
            "cost": c3_cost,
            "parse_success": c3_ok,
            "raw_response": c3_text,
            "parsed_json": c3_parsed,
            "analysis_char_count": len(final_analysis)
        },
        "totals": {
            "prompt_tokens": total_prompt_tokens,
            "candidates_tokens": total_candidates_tokens,
            "total_tokens": total_prompt_tokens + total_candidates_tokens,
            "thoughts_tokens": c1_tot_thoughts + c3_thoughts,
            "total_cost_usd": total_cost_usd,
            "total_cost_krw": total_cost_krw,
            "total_api_calls": len(chunks) + 1
        },
        "final_analysis_text": final_analysis
    }
    
    # ----------------------------------------------------
    # 결과 파일 저장
    # ----------------------------------------------------
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_json = RESULTS_DIR / f"c_test_complete_{timestamp}_id1709.json"
    out_md = RESULTS_DIR / f"abc_comparison_complete_{timestamp}_id1709.md"
    
    all_save_data = {
        "timestamp": timestamp,
        "video_info": vinfo,
        "result_a": res_a,
        "result_b": res_b,
        "result_c": res_c,
        "eval_a_v2": eval_a,
        "eval_b_v2": eval_b,
        "eval_c_v2": eval_c
    }
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(all_save_data, f, ensure_ascii=False, indent=2)
        
    # 비교 마크다운 생성
    from tests.ab_test_pipeline import generate_three_way_comparison_markdown
    md_content = generate_three_way_comparison_markdown(vinfo, res_a, res_b, res_c, eval_a, eval_b, eval_c)
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(md_content)
        
    print(f"\n🎉 C안 단독 테스트 및 A/B/C 비교 완료 및 저장 성공!")
    print(f"  📄 JSON 결과 파일: {out_json}")
    print(f"  📊 마크다운 비교 보고서: {out_md}")
    
    print("\n[A/B/C 최종 핵심 결과 요약]")
    print(f"  ▶ A안 (단일 호출): 글자수 {res_a['analysis_char_count']:,}자 | 고유수치보존 {eval_a['metric_analysis']['number_preservation_ratio_pct']}% | 종합품질 {eval_a['total_score_out_of_100']}점 | 비용 약 {res_a['cost']['total_cost_krw']}원")
    print(f"  ▶ B안 (일괄 추출): 글자수 {res_b['step2_report']['analysis_char_count']:,}자 | 고유수치보존 {eval_b['metric_analysis']['number_preservation_ratio_pct']}% | 종합품질 {eval_b['total_score_out_of_100']}점 | 비용 약 {res_b['totals']['total_cost_krw']}원")
    print(f"  ▶ C안 (구간 추출): 글자수 {res_c['step3_c3_report']['analysis_char_count']:,}자 | 고유수치보존 {eval_c['metric_analysis']['number_preservation_ratio_pct']}% | 종합품질 {eval_c['total_score_out_of_100']}점 | 비용 약 {res_c['totals']['total_cost_krw']}원")
    print(f"  ▶ C1 발굴량: 고유 수치 {tot_counts['metrics']}개 (B1 대비 {tot_counts['metrics'] - res_b['step1_extraction']['metrics_count']:+}개), 고유명사 {tot_counts['entities']}개")
    print(f"  ▶ C2 ➔ C3 보존율: 수치 {c2_to_c3_eval['metric_retention_pct']}%, 엔터티 {c2_to_c3_eval['entity_retention_pct']}%")


if __name__ == "__main__":
    main()
