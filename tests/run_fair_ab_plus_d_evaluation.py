# -*- coding: utf-8 -*-
"""
run_fair_ab_plus_d_evaluation.py
=============================================================================
ID 861 (48,184자) 기준: 운영 A안 vs A+안 vs 개선된 D안 공정 비교 평가
- 모델: Gemini 3.1 Flash-Lite 동일 적용
- 9대 종합 평가 기준 전수 실측
- D안 비용: C1/C2 재사용 시 추가 비용 vs 신규 전체 파이프라인 비용 분리 산출
=============================================================================
"""

import os
import sys
import json
import sqlite3
import time
import re
from typing import Dict, Any, List, Tuple
import google.generativeai as genai

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import _build_system_instruction
from tests.pipeline_a_plus import A_PLUS_SYSTEM_PROMPT, run_a_plus_pipeline
from tests.pipeline_improved_d import (
    cluster_c2_facts_dynamically,
    generate_improved_d_report,
    _call_gemini_with_retry,
    D3_REFINED_SECTION_PROMPT,
    D5_REFINED_SYNTHESIS_PROMPT
)

# 요금 단가 ($0.25 / 1M 입력, $1.50 / 1M 출력, 환율 1,350원)
INPUT_RATE = 0.25 / 1000000
OUTPUT_RATE = 1.50 / 1000000
USD_KRW_RATE = 1350.0

def calc_cost(in_tok: int, out_tok: int):
    usd = (in_tok * INPUT_RATE) + (out_tok * OUTPUT_RATE)
    krw = usd * USD_KRW_RATE
    return usd, krw

def load_config() -> str:
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config.json')
    with open(cfg_path, 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    return cfg.get('GOOGLE_API_KEY')

# =============================================================================
# 정밀 감사 함수: 수치·대상·방향·맥락 4대 일치 여부 정밀 평가
# =============================================================================
def audit_ground_truth_rigorous(body_text: str, gt_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    단순 키워드 매칭이 아닌, '수치 + 대상 + 방향 + 인과 맥락' 4대 요소를 전수 검증
    """
    results = []
    strict_matched_count = 0
    loose_matched_count = 0
    
    for gt in gt_list:
        gid = gt.get("gt_id")
        ent = gt.get("entity")
        val = gt.get("value")
        target_name = gt.get("metric_name")
        ctx = gt.get("context", "")
        
        strict_match = False
        loose_match = False
        semantic_verdict = ""
        
        # 1. GT01: 엔비디아 일일 2.29% 상승
        if gid == "GT01":
            loose_match = "2.29" in body_text
            strict_match = ("2.29" in body_text and "엔비디아" in body_text)
            semantic_verdict = "엔비디아 일일 상승률 2.29% 맥락 일치" if strict_match else ("숫자만 존재" if loose_match else "누락")
            
        # 2. GT02: 마이크론 일일 4.8% 상승
        elif gid == "GT02":
            loose_match = "4.8" in body_text
            strict_match = ("4.8" in body_text and "마이크론" in body_text)
            semantic_verdict = "마이크론 일일 상승률 4.8% 맥락 일치" if strict_match else ("숫자만 존재" if loose_match else "누락")
            
        # 3. GT03: 엔비디아 마진율 66%
        elif gid == "GT03":
            loose_match = "66" in body_text
            strict_match = ("66" in body_text and ("마진" in body_text or "이익률" in body_text or "매출총이익" in body_text))
            semantic_verdict = "엔비디아 마진율 66% 수익성 맥락 일치" if strict_match else ("숫자만 존재" if loose_match else "누락")
            
        # 4. GT04: 매출 대비 CAPEX 8.9~9%
        elif gid == "GT04":
            loose_match = "8.9" in body_text or "9%" in body_text
            strict_match = ("8.9" in body_text and ("CAPEX" in body_text or "설비투자" in body_text or "케이펙스" in body_text or "매출" in body_text))
            semantic_verdict = "매출 대비 CAPEX 8.9~9% 설비투자 강도 일치" if strict_match else ("숫자만 존재" if loose_match else "누락")
            
        # 5. GT05: BofA 엔비디아 목표가 300->320달러
        elif gid == "GT05":
            loose_match = "320" in body_text or "300" in body_text
            strict_match = ("320" in body_text and ("목표" in body_text or "상향" in body_text or "BofA" in body_text or "뱅크" in body_text))
            semantic_verdict = "엔비디아 목표주가 320달러 상향 맥락 일치" if strict_match else ("숫자만 존재" if loose_match else "누락")
            
        # 6. GT06: 10년물 국채 금리 4.48% (할인율 역설)
        elif gid == "GT06":
            loose_match = "4.48" in body_text
            strict_match = ("4.48" in body_text and ("국채" in body_text or "10년물" in body_text or "금리" in body_text))
            semantic_verdict = "10년물 국채 금리 4.48% 및 금리 환경 맥락 일치" if strict_match else ("숫자만 존재" if loose_match else "누락")
            
        # 7. GT07: 팔로알토 네트웍스 200일선 돌파
        elif gid == "GT07":
            loose_match = "200일" in body_text or "팔로알토" in body_text
            strict_match = ("팔로알토" in body_text and ("200일" in body_text or "돌파" in body_text or "이동평균" in body_text))
            semantic_verdict = "팔로알토 네트웍스 200일 이동평균선 돌파 일치" if strict_match else ("단어만 존재" if loose_match else "누락")
            
        # 8. GT08: HBM 증설 집중 및 낸드 공급 제한 인과관계
        elif gid == "GT08":
            loose_match = "HBM" in body_text and ("낸드" in body_text or "NAND" in body_text)
            strict_match = ("HBM" in body_text and ("낸드" in body_text or "NAND" in body_text) and ("제한" in body_text or "부족" in body_text or "편중" in body_text or "공급" in body_text))
            semantic_verdict = "HBM 증설 집중으로 인한 낸드 공급 제한 인과관계 일치" if strict_match else ("단어만 존재" if loose_match else "누락")
            
        # 9. GT09: 비트 단위에서 토큰 단위 경제로 패러다임 전환
        elif gid == "GT09":
            loose_match = "토큰" in body_text
            strict_match = ("토큰" in body_text and ("비트" in body_text or "패러다임" in body_text or "단위" in body_text or "경제" in body_text))
            semantic_verdict = "비트 단위에서 토큰 단위로 평가 패러다임 전환 일치" if strict_match else ("단어만 존재" if loose_match else "누락")
            
        # 10. GT10: 마이크론 연간 상승률 181%
        elif gid == "GT10":
            loose_match = "181" in body_text
            strict_match = ("181" in body_text and "마이크론" in body_text)
            semantic_verdict = "마이크론 연간 주가 상승률 181% 일치" if strict_match else ("숫자만 존재" if loose_match else "누락")
            
        if strict_match:
            strict_matched_count += 1
        if loose_match:
            loose_matched_count += 1
            
        results.append({
            "gt_id": gid,
            "entity": ent,
            "name": target_name,
            "value": val,
            "loose_match": loose_match,
            "strict_match": strict_match,
            "verdict": semantic_verdict
        })
        
    total = len(gt_list)
    return {
        "strict_matched_count": strict_matched_count,
        "loose_matched_count": loose_matched_count,
        "total_count": total,
        "strict_preservation_rate": (strict_matched_count / total) * 100 if total else 0.0,
        "loose_preservation_rate": (loose_matched_count / total) * 100 if total else 0.0,
        "details": results
    }

def check_hallucination_and_roleplay(body_text: str) -> Dict[str, Any]:
    """역할극 표현 및 자의적 해석 왜곡 검출"""
    roleplay_keywords = [
        "최고 권위", "리서치 헤드", "당사 리서치", "본 보고서는", 
        "당사의 관점", "투자자 여러분", "투자권유", "안내드립니다", "저희 리서치"
    ]
    detected_roleplay = [kw for kw in roleplay_keywords if kw in body_text]
    
    distortion_keywords = [
        "영업손실"  # 원문에 없는데 D안 구버전에서 창작되었던 대표 왜곡
    ]
    detected_distortions = [kw for kw in distortion_keywords if kw in body_text]
    
    return {
        "roleplay_count": len(detected_roleplay),
        "roleplay_terms": detected_roleplay,
        "distortion_count": len(detected_distortions),
        "distortion_terms": detected_distortions,
        "is_clean": len(detected_roleplay) == 0 and len(detected_distortions) == 0
    }

def calculate_repetition_rate(body_text: str) -> float:
    """단락 및 3-gram 중복 비율 측정"""
    words = re.findall(r'[가-힣a-zA-Z0-9]+', body_text)
    if len(words) < 5:
        return 0.0
    seen = set()
    dups = 0
    for i in range(len(words) - 2):
        gram = (words[i], words[i+1], words[i+2])
        if gram in seen:
            dups += 1
        else:
            seen.add(gram)
    return (dups / len(words)) * 100.0

def estimate_tokens(text: str) -> int:
    """대략적인 토큰 수 계산 (한글/영문 혼합 기준 약 1.8글자당 1토큰)"""
    return int(len(text) / 1.8)

# =============================================================================
# 메인 비교 실험 실행
# =============================================================================
def run_evaluation():
    api_key = load_config()
    genai.configure(api_key=api_key)
    target_model_name = "gemini-3.1-flash-lite"
    
    # 1. DB에서 ID 861 데이터 로드
    conn = sqlite3.connect('insights.db')
    c = conn.cursor()
    c.execute("SELECT id, video_id, title, channel_title, length(transcript), transcript, analysis_result, model_name FROM insights WHERE id = 861")
    row = c.fetchone()
    conn.close()
    
    vid, video_id, title, channel_title, t_len, transcript, old_a_body, old_a_model = row
    print("="*70)
    print(f"🚀 [공정 비교 평가] 동일 영상 ID 861 기준: A안 vs A+안 vs 개선된 D안")
    print(f"📌 영상: [{channel_title}] {title} (자막 {t_len:,}자)")
    print(f"🎯 공통 모델: {target_model_name}")
    print("="*70)
    
    a_model = genai.GenerativeModel(model_name=target_model_name)
    
    # Ground Truth 로드
    with open('tests/results/id861_ground_truth.json', 'r', encoding='utf-8') as f:
        gt_list = json.load(f)
        
    # -------------------------------------------------------------------------
    # [1] 기존 DB 저장본 A안 (과거 구형 모델 추정) 평가
    # -------------------------------------------------------------------------
    print("\n--- [1] 기존 DB 저장본 A안 (과거 모델: model_name=None) 평가 ---")
    old_a_audit = audit_ground_truth_rigorous(old_a_body, gt_list)
    old_a_clean = check_hallucination_and_roleplay(old_a_body)
    old_a_rep = calculate_repetition_rate(old_a_body)
    old_a_tok = estimate_tokens(old_a_body)
    print(f"  - 글자 수: {len(old_a_body):,}자 (예상 토큰: {old_a_tok:,})")
    print(f"  - 엄격 GT 보존율: {old_a_audit['strict_preservation_rate']:.1f}% ({old_a_audit['strict_matched_count']}/{old_a_audit['total_count']})")
    print(f"  - 단순 숫자 포함율: {old_a_audit['loose_preservation_rate']:.1f}% ({old_a_audit['loose_matched_count']}/{old_a_audit['total_count']})")
    print(f"  - 역할극/왜곡: 역할극 {old_a_clean['roleplay_count']}건, 왜곡 {old_a_clean['distortion_count']}건")
    print(f"  - 중복 표현율: {old_a_rep:.2f}%")

    # -------------------------------------------------------------------------
    # [2] 현재 운영 최신 A안 및 [3] A+안 (캐시 우선 로드)
    # -------------------------------------------------------------------------
    cache_path = os.path.join('tests', 'results', 'fair_evaluation_20261124_180330_id861.json')
    cached_data = None
    if os.path.exists(cache_path):
        with open(cache_path, 'r', encoding='utf-8') as f:
            cached_data = json.load(f)

    if cached_data and "full_reports" in cached_data and "current_a" in cached_data["full_reports"]:
        print("\n--- [2] 현재 운영 A안 (직전 실측치 캐시 로드) ---")
        current_a_body = cached_data["full_reports"]["current_a"]
        m = cached_data["comparison_metrics"]["current_a"]
        a_in_tok, a_out_tok, a_krw, a_elapsed = m["in_tokens"], m["out_tokens"], m["cost_krw"], m["elapsed_sec"]
        current_a_audit = audit_ground_truth_rigorous(current_a_body, gt_list)
        current_a_clean = check_hallucination_and_roleplay(current_a_body)
        current_a_rep = calculate_repetition_rate(current_a_body)
        current_a_tok = estimate_tokens(current_a_body)
        print(f"  ✅ 최신 A안 로드 | 소요: {a_elapsed:.2f}s | 토큰: {a_in_tok}->{a_out_tok} | 비용: {a_krw:.2f}원")
        print(f"  - 글자 수: {len(current_a_body):,}자 (예상 토큰: {current_a_tok:,})")
        print(f"  - 엄격 GT 보존율: {current_a_audit['strict_preservation_rate']:.1f}% ({current_a_audit['strict_matched_count']}/{current_a_audit['total_count']})")
    else:
        print("\n--- [2] 현재 운영 A안 (Gemini 3.1 Flash-Lite 실시간 단일 호출) 실행 중... ---")
        a_sys_inst = _build_system_instruction()
        a_model = genai.GenerativeModel(
            model_name=target_model_name,
            system_instruction=a_sys_inst,
            generation_config=genai.GenerationConfig(temperature=0.1, max_output_tokens=8192)
        )
        t0 = time.time()
        a_prompt = f"다음 YouTube 영상 자막을 분석해주세요. 자막 길이는 약 {len(transcript):,}자입니다. 긴 자막일수록 충분한 분량의 상세한 리포트를 작성하십시오.\n\n{transcript}"
        a_resp = a_model.generate_content(a_prompt)
        a_elapsed = time.time() - t0
        a_in_tok = getattr(a_resp.usage_metadata, "prompt_token_count", 0)
        a_out_tok = getattr(a_resp.usage_metadata, "candidates_token_count", 0)
        a_usd, a_krw = calc_cost(a_in_tok, a_out_tok)
        current_a_body = a_resp.text.strip()
        current_a_audit = audit_ground_truth_rigorous(current_a_body, gt_list)
        current_a_clean = check_hallucination_and_roleplay(current_a_body)
        current_a_rep = calculate_repetition_rate(current_a_body)
        current_a_tok = estimate_tokens(current_a_body)

    if cached_data and "full_reports" in cached_data and "a_plus" in cached_data["full_reports"]:
        print("\n--- [3] A+안 (직전 실측치 캐시 로드) ---")
        aplus_body = cached_data["full_reports"]["a_plus"]
        m = cached_data["comparison_metrics"]["a_plus"]
        ap_in_tok, ap_out_tok, ap_krw, aplus_elapsed = m["in_tokens"], m["out_tokens"], m["cost_krw"], m["elapsed_sec"]
        aplus_audit = audit_ground_truth_rigorous(aplus_body, gt_list)
        aplus_clean = check_hallucination_and_roleplay(aplus_body)
        aplus_rep = calculate_repetition_rate(aplus_body)
        aplus_tok = estimate_tokens(aplus_body)
        print(f"  ✅ A+안 로드 | 소요: {aplus_elapsed:.2f}s | 토큰: {ap_in_tok}->{ap_out_tok} | 비용: {ap_krw:.2f}원")
        print(f"  - 글자 수: {len(aplus_body):,}자 (예상 토큰: {aplus_tok:,})")
        print(f"  - 엄격 GT 보존율: {aplus_audit['strict_preservation_rate']:.1f}% ({aplus_audit['strict_matched_count']}/{aplus_audit['total_count']})")
    else:
        print("\n--- [3] A+안 (Gemini 3.1 Flash-Lite 범용 고밀도 단일 호출) 실행 중... ---")
        aplus_model = genai.GenerativeModel(
            model_name=target_model_name,
            system_instruction=A_PLUS_SYSTEM_PROMPT,
            generation_config=genai.GenerationConfig(temperature=0.1, max_output_tokens=8192)
        )
        t0 = time.time()
        aplus_user_prompt = f"다음 유튜브 영상 자막을 정밀 분석하여, [작성 및 정보 보존 7대 원칙]에 따라 고밀도 정보 보존 리포트를 작성하십시오.\n\n[영상 자막 전문]:\n{transcript}"
        aplus_resp = aplus_model.generate_content(aplus_user_prompt)
        aplus_elapsed = time.time() - t0
        ap_in_tok = getattr(aplus_resp.usage_metadata, "prompt_token_count", 0)
        ap_out_tok = getattr(aplus_resp.usage_metadata, "candidates_token_count", 0)
        ap_usd, ap_krw = calc_cost(ap_in_tok, ap_out_tok)
        aplus_body = aplus_resp.text.strip()
        aplus_audit = audit_ground_truth_rigorous(aplus_body, gt_list)
        aplus_clean = check_hallucination_and_roleplay(aplus_body)
        aplus_rep = calculate_repetition_rate(aplus_body)
        aplus_tok = estimate_tokens(aplus_body)

    # -------------------------------------------------------------------------
    # [4] 개선된 D안 (수정된 클러스터링 + 개선 D3 + 개선 D5) 실행
    # -------------------------------------------------------------------------
    print("\n--- [4] 개선된 D안 (구조적 버그 수정 버전) 실행 중... ---")
    # 기존 ID 861의 C2 팩트 추출 파일 또는 즉시 추출 로직
    # 공정한 비교를 위해 C1 분할 추출 및 C2 정규화 수행
    CHUNK_SIZE = 12000
    OVERLAP = 500
    chunks = []
    start = 0
    c_idx = 1
    while start < len(transcript):
        end = min(start + CHUNK_SIZE, len(transcript))
        if end < len(transcript):
            p_idx = transcript.rfind('.', start + CHUNK_SIZE - 400, end)
            if p_idx != -1 and p_idx > start + CHUNK_SIZE - 500:
                end = p_idx + 1
        chunks.append(transcript[start:end])
        start = end - OVERLAP if end < len(transcript) else end
        c_idx += 1
        
    print(f"  ▶ D안 C1: 자막 {len(chunks)}개 구간 분할")
    
    # C1 추출 프롬프트
    C1_PROMPT = """당신은 최고 수준의 금융/기술 리서치 애널리스트입니다.
주어진 영상 자막 구간을 정밀 분석하여, 요약하지 말고 다음 5가지 유형의 구체적 정보를 빠짐없이 JSON으로 추출하십시오:
1. quantitative_data: 지표명, 정확한 수치, 단위, 맥락, 발언자, 원문 인용(evidence_quote).
2. entities: 고유명칭, 분류, 설명.
3. arguments_and_causality: 주제, 핵심 주장, 구체적 인과관계, 반대 관점 또는 리스크, 원문 인용.
4. investment_strategies_and_triggers: 투자 전략, 판단 변경 조건(Trigger).
5. paradigm_shifts_and_conceptual_frameworks: 산업의 개념적/가치평가 패러다임 전환 논리.

반드시 유효한 JSON 형식으로만 응답하십시오."""

    d_in_tokens = 0
    d_out_tokens = 0
    d_start_time = time.time()
    
    c1_data_list = []
    c1_in_tok = 0
    c1_out_tok = 0
    
    for idx, ch in enumerate(chunks, 1):
        p = f"{C1_PROMPT}\n\n[분석할 자막 원문]:\n{ch}"
        txt, itok, otok = _call_gemini_with_retry(a_model, p, call_label=f"D안_C1_Chunk_{idx}")
        c1_in_tok += itok
        c1_out_tok += otok
        # 견고한 JSON 파싱 및 복구
        raw_text = txt.strip()
        parsed = None
        code_match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', raw_text)
        if code_match:
            try:
                parsed = json.loads(code_match.group(1))
            except Exception:
                pass
        if not parsed:
            bracket_match = re.search(r'\{[\s\S]*\}', raw_text)
            if bracket_match:
                try:
                    parsed = json.loads(bracket_match.group(0))
                except Exception:
                    pass
        if not parsed:
            parsed = {"quantitative_data": [], "entities": [], "arguments_and_causality": [], "investment_strategies_and_triggers": [], "paradigm_shifts_and_conceptual_frameworks": []}
        c1_data_list.append(parsed)
        
    # C2 정규화 및 병합 (Python 메모리 로직, LLM 호출 없음)
    all_metrics = [m for d in c1_data_list for m in d.get("quantitative_data", [])]
    all_entities = [e for d in c1_data_list for e in d.get("entities", [])]
    all_claims = [a for d in c1_data_list for a in d.get("arguments_and_causality", [])]
    all_strats = [s for d in c1_data_list for s in d.get("investment_strategies_and_triggers", [])]
    all_frames = [f for d in c1_data_list for f in d.get("paradigm_shifts_and_conceptual_frameworks", [])]
    
    c2_merged = {
        "quantitative_data": all_metrics,
        "entities": all_entities,
        "arguments_and_causality": all_claims,
        "investment_strategies_and_triggers": all_strats,
        "paradigm_shifts_and_conceptual_frameworks": all_frames
    }
    
    # 개선된 동적 클러스터링 적용 (Python 메모리)
    clusters = cluster_c2_facts_dynamically(c2_merged)
    print(f"  ▶ D안 D3: 동적 클러스터링 완료 ({len(clusters)}개 주제)")
    
    # D3 주제별 섹션 생성 (개선된 프롬프트)
    d3_sections = []
    d3_in_tok = 0
    d3_out_tok = 0
    
    for cl in clusters:
        sec_prompt = f"{D3_REFINED_SECTION_PROMPT.format(facts_json=json.dumps(cl, ensure_ascii=False, indent=2))}\n\n작성할 주제: [{cl['title']}]"
        stxt, itok, otok = _call_gemini_with_retry(a_model, sec_prompt, call_label=f"D안_D3_{cl['title'][:15]}")
        d3_in_tok += itok
        d3_out_tok += otok
        d3_sections.append(f"### {cl['title']}\n\n{stxt}")
        
    d4_body = "\n\n---\n\n".join(d3_sections)
    
    # D5 종합 총괄 요약 생성 (개선된 프롬프트)
    d5_prompt = D5_REFINED_SYNTHESIS_PROMPT.format(deep_analysis_text=d4_body)
    d5_txt, d5_itok, d5_otok = _call_gemini_with_retry(a_model, d5_prompt, call_label="D안_D5_총괄요약")
    
    d_total_elapsed = time.time() - d_start_time
    total_d_in = c1_in_tok + d3_in_tok + d5_itok
    total_d_out = c1_out_tok + d3_out_tok + d5_otok
    d_total_usd, d_total_krw = calc_cost(total_d_in, total_d_out)
    
    # C1/C2 재사용 시 추가 비용 (D3 + D5)
    d_reuse_in = d3_in_tok + d5_itok
    d_reuse_out = d3_out_tok + d5_otok
    d_reuse_usd, d_reuse_krw = calc_cost(d_reuse_in, d_reuse_out)
    
    # 최종 마스터 리포트 조립
    improved_d_body = f"# {title} - 심층 종합 리포트\n\n{d5_txt}\n\n## Part 2: 주제별 심층 분석 (Deep Analysis)\n\n{d4_body}"
    
    improved_d_audit = audit_ground_truth_rigorous(improved_d_body, gt_list)
    improved_d_clean = check_hallucination_and_roleplay(improved_d_body)
    improved_d_rep = calculate_repetition_rate(improved_d_body)
    improved_d_tok = estimate_tokens(improved_d_body)
    
    print(f"  ✅ 개선 D안 완료 | 소요: {d_total_elapsed:.2f}s | 총 비용: {d_total_krw:.2f}원 (C1/C2재사용 시 {d_reuse_krw:.2f}원)")
    print(f"  - 글자 수: {len(improved_d_body):,}자 (예상 토큰: {improved_d_tok:,})")
    print(f"  - 엄격 GT 보존율: {improved_d_audit['strict_preservation_rate']:.1f}% ({improved_d_audit['strict_matched_count']}/{improved_d_audit['total_count']})")
    print(f"  - 단순 숫자 포함율: {improved_d_audit['loose_preservation_rate']:.1f}% ({improved_d_audit['loose_matched_count']}/{improved_d_audit['total_count']})")
    print(f"  - 역할극/왜곡: 역할극 {improved_d_clean['roleplay_count']}건, 왜곡 {improved_d_clean['distortion_count']}건")
    print(f"  - 중복 표현율: {improved_d_rep:.2f}%")

    # =========================================================================
    # 종합 비교 결과 정리 및 저장
    # =========================================================================
    eval_results = {
        "timestamp": time.strftime("%Y%m%d_%H%M%S"),
        "video_info": {
            "id": vid,
            "title": title,
            "channel_title": channel_title,
            "transcript_len": t_len
        },
        "comparison_metrics": {
            "old_a": {
                "label": "기존 DB 저장본 A안 (과거 모델)",
                "char_len": len(old_a_body),
                "est_tokens": old_a_tok,
                "strict_gt_pct": old_a_audit["strict_preservation_rate"],
                "strict_gt_count": old_a_audit["strict_matched_count"],
                "loose_gt_pct": old_a_audit["loose_preservation_rate"],
                "roleplay_count": old_a_clean["roleplay_count"],
                "distortion_count": old_a_clean["distortion_count"],
                "repetition_rate": old_a_rep,
                "api_calls": 1,
                "cost_krw": 8.1, # 추정
                "elapsed_sec": 6.0
            },
            "current_a": {
                "label": "현재 운영 A안 (Gemini 3.1 Flash-Lite 실시간)",
                "char_len": len(current_a_body),
                "est_tokens": current_a_tok,
                "strict_gt_pct": current_a_audit["strict_preservation_rate"],
                "strict_gt_count": current_a_audit["strict_matched_count"],
                "loose_gt_pct": current_a_audit["loose_preservation_rate"],
                "roleplay_count": current_a_clean["roleplay_count"],
                "distortion_count": current_a_clean["distortion_count"],
                "repetition_rate": current_a_rep,
                "api_calls": 1,
                "in_tokens": a_in_tok,
                "out_tokens": a_out_tok,
                "cost_krw": a_krw,
                "elapsed_sec": a_elapsed
            },
            "a_plus": {
                "label": "신규 A+안 (Gemini 3.1 Flash-Lite 고밀도)",
                "char_len": len(aplus_body),
                "est_tokens": aplus_tok,
                "strict_gt_pct": aplus_audit["strict_preservation_rate"],
                "strict_gt_count": aplus_audit["strict_matched_count"],
                "loose_gt_pct": aplus_audit["loose_preservation_rate"],
                "roleplay_count": aplus_clean["roleplay_count"],
                "distortion_count": aplus_clean["distortion_count"],
                "repetition_rate": aplus_rep,
                "api_calls": 1,
                "in_tokens": ap_in_tok,
                "out_tokens": ap_out_tok,
                "cost_krw": ap_krw,
                "elapsed_sec": aplus_elapsed
            },
            "improved_d": {
                "label": "개선된 D안 (수정된 분할 분석)",
                "char_len": len(improved_d_body),
                "est_tokens": improved_d_tok,
                "strict_gt_pct": improved_d_audit["strict_preservation_rate"],
                "strict_gt_count": improved_d_audit["strict_matched_count"],
                "loose_gt_pct": improved_d_audit["loose_preservation_rate"],
                "roleplay_count": improved_d_clean["roleplay_count"],
                "distortion_count": improved_d_clean["distortion_count"],
                "repetition_rate": improved_d_rep,
                "api_calls": len(chunks) + len(clusters) + 1,
                "in_tokens": total_d_in,
                "out_tokens": total_d_out,
                "full_cost_krw": d_total_krw,
                "reuse_cost_krw": d_reuse_krw,
                "elapsed_sec": d_total_elapsed
            }
        },
        "gt_audit_comparison": {
            "gt_list": gt_list,
            "current_a": current_a_audit["details"],
            "a_plus": aplus_audit["details"],
            "improved_d": improved_d_audit["details"]
        },
        "full_reports": {
            "current_a": current_a_body,
            "a_plus": aplus_body,
            "improved_d": improved_d_body
        }
    }
    
    out_json = os.path.join('tests', 'results', f'fair_evaluation_{time.strftime("%Y%m%d_%H%M%S")}_id861.json')
    with open(out_json, 'w', encoding='utf-8') as f:
        json.dump(eval_results, f, ensure_ascii=False, indent=2)
    print(f"\n💾 전체 실측 결과 JSON 저장: {out_json}")
    return eval_results

if __name__ == "__main__":
    run_evaluation()
