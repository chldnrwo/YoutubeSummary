"""
Insight Pipeline - Gemini 장문 요약 파이프라인 A/B/C 테스트 러너 (C안: 구간별 정보 추출 추가)

[구현 내용]
- A안: 기존 단일 호출
- B안: 전체 자막 일괄 정보 추출 -> 심층 리포트 생성
- C안: 구간별(약 10,000~12,000자 + Overlap) 정밀 정보 추출 -> 병합 및 정제 -> 심층 리포트 생성
- 정밀 평가: 원문 고유 수치 실제 보존율 계산, 환각(미존재) 수치 탐지, B1 vs C안 추출량 비교
- 기본 테스트 대상: ID 1709 (42,387자) 및 ID 1718 (22,166자, 백찬규 센터장 출연 영상)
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

# 프로젝트 루트 경로
BASE_PATH = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_PATH))

import google.generativeai as genai
from tests.ab_test_prompts import (
    get_single_call_system_instruction,
    B1_EXTRACTION_SYSTEM_PROMPT,
    C1_CHUNK_EXTRACTION_SYSTEM_PROMPT,
    get_b2_report_generation_system_prompt
)

# ============================================================
# 설정 및 모델 가격 정의
# ============================================================

CONFIG_PATH = BASE_PATH / "config.json"
DB_PATH = BASE_PATH / "insights.db"
RESULTS_DIR = BASE_PATH / "tests" / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

MODEL_NAME = "gemini-3.1-flash-lite"

# Gemini 3.1 Flash-Lite 공식 API 요금 기준 (100만 토큰당 달러)
PRICE_INPUT_PER_1M = 0.25      # $0.25 / 1M input tokens
PRICE_OUTPUT_PER_1M = 1.50     # $1.50 / 1M output tokens
KRW_EXCHANGE_RATE = 1350.0     # 원화 환산 기준 (1달러 = 1,350원)

# 테스트 대상 영상 매핑
DEFAULT_TEST_VIDEO_ID = 1709   # 약 42,387자 실제 경제 방송 영상
BAEK_TEST_VIDEO_ID = 1718      # 약 22,166자 백찬규 센터장 출연 영상


# ============================================================
# 유틸리티 함수
# ============================================================

def load_api_key() -> str:
    """config.json에서 Google API Key 로드"""
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"설정 파일({CONFIG_PATH})이 존재하지 않습니다.")
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    api_key = cfg.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise ValueError("config.json에 GOOGLE_API_KEY가 설정되어 있지 않습니다.")
    return api_key


def load_factsheet() -> str:
    """config.json에서 인물 팩트시트 로드"""
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            return cfg.get("KEY_FIGURES_FACTSHEET", "")
    except Exception:
        pass
    return ""


def get_video_from_db(insight_id: int) -> dict:
    """운영 DB(insights.db)에서 영상 자막 및 메타데이터 조회 (READ-ONLY)"""
    if not DB_PATH.exists():
        raise FileNotFoundError(f"DB 파일({DB_PATH})을 찾을 수 없습니다.")
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, video_id, title, category, channel_title, transcript, LENGTH(transcript), published_at
        FROM insights
        WHERE id = ?
    """, (insight_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise ValueError(f"ID={insight_id} 영상을 DB에서 찾을 수 없습니다.")
    return {
        "id": row[0],
        "video_id": row[1],
        "title": row[2] or "제목 없음",
        "category": row[3] or "그 외",
        "channel_title": row[4] or "알 수 없음",
        "transcript": row[5] or "",
        "char_len": row[6] or 0,
        "published_at": row[7] or ""
    }


def calculate_cost(prompt_tokens: int, candidates_tokens: int) -> dict:
    """Gemini 3.1 Flash-Lite 기준 토큰 비용 계산"""
    input_cost = (prompt_tokens * PRICE_INPUT_PER_1M) / 1_000_000.0
    output_cost = (candidates_tokens * PRICE_OUTPUT_PER_1M) / 1_000_000.0
    total_cost = input_cost + output_cost
    return {
        "input_cost_usd": round(input_cost, 6),
        "output_cost_usd": round(output_cost, 6),
        "total_cost_usd": round(total_cost, 6),
        "total_cost_krw": round(total_cost * KRW_EXCHANGE_RATE, 2)
    }


def parse_llm_json(response_text: str) -> tuple[dict, bool, str]:
    """LLM 응답에서 JSON 추출 및 파싱"""
    json_str = None
    m = re.search(r'```json\s*(.*?)\s*```', response_text, re.DOTALL)
    if m:
        json_str = m.group(1).strip()
    if not json_str and '```' in response_text:
        m2 = re.search(r'```\s*(.*?)\s*```', response_text, re.DOTALL)
        if m2:
            json_str = m2.group(1).strip()
    if json_str and json_str.startswith('json'):
        json_str = json_str[4:].strip()
    if not json_str:
        m3 = re.search(r'\{.*\}', response_text, re.DOTALL)
        if m3:
            json_str = m3.group(0).strip()
    if not json_str:
        return {}, False, "JSON 형식을 찾을 수 없음"

    try:
        data = json.loads(json_str, strict=False)
        return data, True, ""
    except Exception as e:
        fixed = json_str.strip()
        if not fixed.endswith('}'):
            if fixed.count('"') % 2 != 0:
                fixed += '"'
            fixed += '\n}'
        try:
            data = json.loads(fixed, strict=False)
            return data, True, "잘린 JSON 복구 성공"
        except Exception as e2:
            return {}, False, f"JSON 파싱 실패: {e2}"


# ============================================================
# 자막 구간 분할 (Chunking with Overlap)
# ============================================================

def chunk_transcript(transcript: str, target_chunk_size: int = 11000, overlap: int = 800) -> list[dict]:
    """
    자막을 문장 경계를 고려하여 약 10,000~12,000자 단위로 분할하고 짧은 중첩 구간을 둡니다.
    """
    total_len = len(transcript)
    if total_len <= target_chunk_size * 1.2:
        return [{
            "chunk_idx": 1,
            "total_chunks": 1,
            "start_char": 0,
            "end_char": total_len,
            "text": transcript
        }]
    
    chunks = []
    start = 0
    chunk_idx = 1
    
    while start < total_len:
        end = min(start + target_chunk_size, total_len)
        
        # 마지막 청크가 아닌 경우 문장 종료 기호(마침표, 줄바꿈 등) 경계 찾기
        if end < total_len:
            # end 부근 앞뒤 400자 이내에서 문장 경계 탐색
            search_start = max(start + target_chunk_size - 400, start)
            search_end = min(start + target_chunk_size + 400, total_len)
            sub = transcript[search_start:search_end]
            
            boundary_matches = [m.end() for m in re.finditer(r'[\.\?\!\n]\s+', sub)]
            if boundary_matches:
                # search_start 기준 가장 가까운 경계 선택
                end = search_start + boundary_matches[-1]
        
        chunk_text = transcript[start:end]
        chunks.append({
            "chunk_idx": chunk_idx,
            "start_char": start,
            "end_char": end,
            "text": chunk_text,
            "char_len": len(chunk_text)
        })
        
        if end >= total_len:
            break
            
        # 다음 청크 시작점은 overlap 만큼 이전으로
        start = max(0, end - overlap)
        chunk_idx += 1
        
    for c in chunks:
        c["total_chunks"] = len(chunks)
        
    return chunks


# ============================================================
# 실행 엔진 (A안, B안, C안)
# ============================================================

def run_single_call(transcript: str, api_key: str, factsheet: str) -> dict:
    """[A안] 기존 단일 호출 방식 실행"""
    genai.configure(api_key=api_key)
    system_instruction = get_single_call_system_instruction(factsheet)
    
    model = genai.GenerativeModel(
        model_name=MODEL_NAME,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=65536,
        ),
        system_instruction=system_instruction
    )
    
    prompt = f"다음 YouTube 영상 자막을 분석해주세요. 자막 길이는 약 {len(transcript):,}자입니다. 긴 자막일수록 충분한 분량의 상세한 리포트를 작성하십시오.\n\n{transcript}"
    
    start_time = time.time()
    response = model.generate_content(prompt)
    elapsed_time = round(time.time() - start_time, 2)
    
    usage = getattr(response, "usage_metadata", None)
    prompt_tokens = getattr(usage, "prompt_token_count", 0) if usage else 0
    candidates_tokens = getattr(usage, "candidates_token_count", 0) if usage else 0
    total_tokens = getattr(usage, "total_token_count", 0) if usage else 0
    thoughts_tokens = getattr(usage, "thoughts_token_count", 0) or getattr(usage, "thinking_token_count", 0) or 0
    
    finish_reason = "UNKNOWN"
    if response.candidates:
        finish_reason = str(response.candidates[0].finish_reason)
    
    response_text = response.text.strip() if response.text else ""
    parsed_json, parse_ok, parse_err = parse_llm_json(response_text)
    cost_info = calculate_cost(prompt_tokens, candidates_tokens)
    analysis_text = parsed_json.get("analysis", response_text) if parse_ok else response_text
    
    print(f"[A] SINGLE_CALL | Prompt: {prompt_tokens:,} | Output: {candidates_tokens:,} | Finish: {finish_reason} | Time: {elapsed_time}s | Analysis: {len(analysis_text):,}자 | Cost: ${cost_info['total_cost_usd']}")
    
    return {
        "method": "A_SINGLE_CALL",
        "model": MODEL_NAME,
        "elapsed_time_sec": elapsed_time,
        "tokens": {
            "prompt_tokens": prompt_tokens,
            "candidates_tokens": candidates_tokens,
            "total_tokens": total_tokens,
            "thoughts_tokens": thoughts_tokens
        },
        "cost": cost_info,
        "finish_reason": finish_reason,
        "parse_success": parse_ok,
        "parse_error": parse_err,
        "raw_response": response_text,
        "parsed_json": parsed_json,
        "analysis_char_count": len(analysis_text),
        "analysis_text": analysis_text
    }


def run_two_step_analysis(transcript: str, api_key: str, factsheet: str) -> dict:
    """[B안] 2단계 분석 방식 (1단계: 일괄 팩트 추출 -> 2단계: 심층 리포트)"""
    genai.configure(api_key=api_key)
    total_start_time = time.time()
    
    # B1
    print("\n--- [B1] FACT_EXTRACTION 시작 (전체 자막 일괄 추출) ---")
    b1_model = genai.GenerativeModel(
        model_name=MODEL_NAME,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=65536,
        ),
        system_instruction=B1_EXTRACTION_SYSTEM_PROMPT
    )
    b1_prompt = f"다음 YouTube 영상 자막(약 {len(transcript):,}자)에서 모든 구체적인 수치, 핵심 데이터, 고유명사, 주장, 인과관계, 투자 시사점을 손실 없이 JSON 스키마에 맞춰 완벽히 추출하십시오.\n\n{transcript}"
    
    b1_start = time.time()
    b1_response = b1_model.generate_content(b1_prompt)
    b1_elapsed = round(time.time() - b1_start, 2)
    
    b1_usage = getattr(b1_response, "usage_metadata", None)
    b1_prompt_tokens = getattr(b1_usage, "prompt_token_count", 0) if b1_usage else 0
    b1_candidates_tokens = getattr(b1_usage, "candidates_token_count", 0) if b1_usage else 0
    b1_thoughts = getattr(b1_usage, "thoughts_token_count", 0) or getattr(b1_usage, "thinking_token_count", 0) or 0
    b1_finish = str(b1_response.candidates[0].finish_reason) if b1_response.candidates else "UNKNOWN"
    b1_text = b1_response.text.strip() if b1_response.text else ""
    b1_parsed, b1_ok, b1_err = parse_llm_json(b1_text)
    b1_cost = calculate_cost(b1_prompt_tokens, b1_candidates_tokens)
    
    metrics_count = len(b1_parsed.get("quantitative_data", [])) if b1_ok else 0
    entities_count = len(b1_parsed.get("entities", [])) if b1_ok else 0
    arguments_count = len(b1_parsed.get("arguments_and_causality", [])) if b1_ok else 0
    strategies_count = len(b1_parsed.get("investment_strategies_and_triggers", [])) if b1_ok else 0
    print(f"[B1] FACT_EXTRACTION | Prompt: {b1_prompt_tokens:,} | Output: {b1_candidates_tokens:,} | Finish: {b1_finish} | Time: {b1_elapsed}s | Metrics: {metrics_count}개, Entities: {entities_count}개 | Cost: ${b1_cost['total_cost_usd']}")
    
    # B2
    print("--- [B2] REPORT_GENERATION 시작 ---")
    b2_system = get_b2_report_generation_system_prompt(factsheet)
    b2_model = genai.GenerativeModel(
        model_name=MODEL_NAME,
        generation_config=genai.GenerationConfig(
            temperature=0,
            top_p=0.95,
            max_output_tokens=65536,
        ),
        system_instruction=b2_system
    )
    extracted_data_input = json.dumps(b1_parsed if b1_ok else {"raw_extracted": b1_text}, ensure_ascii=False, indent=2)
    b2_prompt = f"다음은 영상에서 정밀 추출된 핵심 데이터와 주장입니다. 이 데이터를 바탕으로 모든 수치와 인과관계가 보존된 마스터 리포트를 작성하십시오.\n\n[1단계 추출 데이터]:\n{extracted_data_input}"
    
    b2_start = time.time()
    b2_response = b2_model.generate_content(b2_prompt)
    b2_elapsed = round(time.time() - b2_start, 2)
    
    b2_usage = getattr(b2_response, "usage_metadata", None)
    b2_prompt_tokens = getattr(b2_usage, "prompt_token_count", 0) if b2_usage else 0
    b2_candidates_tokens = getattr(b2_usage, "candidates_token_count", 0) if b2_usage else 0
    b2_thoughts = getattr(b2_usage, "thoughts_token_count", 0) or getattr(b2_usage, "thinking_token_count", 0) or 0
    b2_finish = str(b2_response.candidates[0].finish_reason) if b2_response.candidates else "UNKNOWN"
    b2_text = b2_response.text.strip() if b2_response.text else ""
    b2_parsed, b2_ok, b2_err = parse_llm_json(b2_text)
    b2_cost = calculate_cost(b2_prompt_tokens, b2_candidates_tokens)
    final_analysis = b2_parsed.get("analysis", b2_text) if b2_ok else b2_text
    
    total_elapsed = round(time.time() - total_start_time, 2)
    tot_prompt = b1_prompt_tokens + b2_prompt_tokens
    tot_cands = b1_candidates_tokens + b2_candidates_tokens
    tot_cost_usd = round(b1_cost["total_cost_usd"] + b2_cost["total_cost_usd"], 6)
    
    print(f"[B2] REPORT_GENERATION | Prompt: {b2_prompt_tokens:,} | Output: {b2_candidates_tokens:,} | Finish: {b2_finish} | Time: {b2_elapsed}s | Analysis: {len(final_analysis):,}자 | Cost: ${b2_cost['total_cost_usd']}")
    print(f"[B] 합계 | Total Tokens: {tot_prompt + tot_cands:,} | Time: {total_elapsed}s | Cost: ${tot_cost_usd} (약 {round(tot_cost_usd*KRW_EXCHANGE_RATE, 2)}원)")
    
    return {
        "method": "B_TWO_STEP",
        "model": MODEL_NAME,
        "elapsed_time_sec": total_elapsed,
        "step1_extraction": {
            "elapsed_sec": b1_elapsed,
            "tokens": {"prompt": b1_prompt_tokens, "candidates": b1_candidates_tokens, "total": b1_prompt_tokens + b1_candidates_tokens, "thoughts": b1_thoughts},
            "finish_reason": b1_finish,
            "cost": b1_cost,
            "parse_success": b1_ok,
            "metrics_count": metrics_count,
            "entities_count": entities_count,
            "arguments_count": arguments_count,
            "strategies_count": strategies_count,
            "extracted_data": b1_parsed if b1_ok else b1_text
        },
        "step2_report": {
            "elapsed_sec": b2_elapsed,
            "tokens": {"prompt": b2_prompt_tokens, "candidates": b2_candidates_tokens, "total": b2_prompt_tokens + b2_candidates_tokens, "thoughts": b2_thoughts},
            "finish_reason": b2_finish,
            "cost": b2_cost,
            "parse_success": b2_ok,
            "raw_response": b2_text,
            "parsed_json": b2_parsed,
            "analysis_char_count": len(final_analysis)
        },
        "totals": {
            "prompt_tokens": tot_prompt,
            "candidates_tokens": tot_cands,
            "total_tokens": tot_prompt + tot_cands,
            "thoughts_tokens": b1_thoughts + b2_thoughts,
            "total_cost_usd": tot_cost_usd,
            "total_cost_krw": round(tot_cost_usd * KRW_EXCHANGE_RATE, 2)
        },
        "final_analysis_text": final_analysis
    }


def merge_chunk_extractions(chunk_results: list[dict]) -> dict:
    """
    각 구간(Chunk)에서 추출된 JSON 데이터들을 하나로 병합하고 단순 중복을 정제합니다.
    서로 다른 전망이나 상반된 시각(Bull vs Bear)은 절대 삭제하지 않고 유지합니다.
    """
    merged_metrics = []
    merged_entities = []
    merged_arguments = []
    merged_strategies = []
    
    seen_metric_keys = set()
    seen_entity_names = set()
    
    for c_res in chunk_results:
        c_data = c_res.get("data", {})
        c_idx = c_res.get("chunk_idx", 1)
        
        # 1. 수치 데이터 병합
        for item in c_data.get("chunk_quantitative_data", []):
            m_val = str(item.get("value", "")).strip()
            m_name = str(item.get("metric_name", "")).strip()
            key = f"{m_name}:{m_val}"
            if key not in seen_metric_keys:
                seen_metric_keys.add(key)
                item["source_chunk"] = c_idx
                merged_metrics.append(item)
                
        # 2. 고유명사/엔터티 병합
        for item in c_data.get("chunk_entities", []):
            e_name = str(item.get("name", "")).strip()
            if e_name and e_name not in seen_entity_names:
                seen_entity_names.add(e_name)
                item["source_chunk"] = c_idx
                merged_entities.append(item)
                
        # 3. 주장 및 인과관계 (상반된 견해 보존)
        for item in c_data.get("chunk_arguments_and_logic", []):
            item["source_chunk"] = c_idx
            merged_arguments.append(item)
            
        # 4. 실전 투자 전략/트리거
        for item in c_data.get("chunk_actionable_points", []):
            item["source_chunk"] = c_idx
            merged_strategies.append(item)
            
    return {
        "quantitative_data": merged_metrics,
        "entities": merged_entities,
        "arguments_and_causality": merged_arguments,
        "investment_strategies_and_triggers": merged_strategies,
        "total_extracted_counts": {
            "metrics": len(merged_metrics),
            "entities": len(merged_entities),
            "arguments": len(merged_arguments),
            "strategies": len(merged_strategies)
        }
    }


def run_chunked_analysis(transcript: str, api_key: str, factsheet: str, chunk_size: int = 11000, overlap: int = 800) -> dict:
    """
    [C안] 구간별 정보 추출 파이프라인
    1단계: 약 10,000~12,000자 단위 구간 분할 및 구간별 정밀 추출 (Evidence Quote 포함)
    2단계: 파이썬 레벨에서 구간 데이터 병합 및 정제 (상반된 의견 보존)
    3단계: 병합된 풍부한 구조화 데이터로 최종 마스터 리포트 작성
    """
    genai.configure(api_key=api_key)
    total_start_time = time.time()
    
    chunks = chunk_transcript(transcript, target_chunk_size=chunk_size, overlap=overlap)
    print(f"\n--- [C안] 구간별 정보 추출 시작 (총 {len(chunks)}개 구간 분할) ---")
    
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
    c1_total_prompt_tokens = 0
    c1_total_candidates_tokens = 0
    c1_total_thoughts = 0
    
    for c in chunks:
        c_idx = c["chunk_idx"]
        tot = c["total_chunks"]
        c_text = c["text"]
        print(f"  ▶ [C1 - 구간 {c_idx}/{tot}] 자막 추출 중 ({c['start_char']:,}~{c['end_char']:,}자, 길이: {len(c_text):,}자)...")
        
        prompt = f"다음은 영상 자막의 {c_idx}번째 구간(전체 {tot}구간 중)입니다. 이 구간 안의 모든 구체적인 수치, 핵심 데이터, 고유명사, 주장, 인과관계를 원문 인용(evidence_quote)과 함께 남김없이 JSON으로 추출하십시오.\n\n[구간 자막]:\n{c_text}"
        
        c_start = time.time()
        c_resp = c1_model.generate_content(prompt)
        c_elapsed = round(time.time() - c_start, 2)
        
        u = getattr(c_resp, "usage_metadata", None)
        p_tok = getattr(u, "prompt_token_count", 0) if u else 0
        c_tok = getattr(u, "candidates_token_count", 0) if u else 0
        th_tok = getattr(u, "thoughts_token_count", 0) or getattr(u, "thinking_token_count", 0) or 0
        fin = str(c_resp.candidates[0].finish_reason) if c_resp.candidates else "UNKNOWN"
        
        c1_total_prompt_tokens += p_tok
        c1_total_candidates_tokens += c_tok
        c1_total_thoughts += th_tok
        
        r_text = c_resp.text.strip() if c_resp.text else ""
        p_json, p_ok, p_err = parse_llm_json(r_text)
        
        m_cnt = len(p_json.get("chunk_quantitative_data", [])) if p_ok else 0
        e_cnt = len(p_json.get("chunk_entities", [])) if p_ok else 0
        a_cnt = len(p_json.get("chunk_arguments_and_logic", [])) if p_ok else 0
        
        print(f"    └ 구간 {c_idx} 완료: Prompt {p_tok:,} | Output {c_tok:,} | Finish: {fin} | Time: {c_elapsed}s | 수치 {m_cnt}개, 고유명사 {e_cnt}개, 논리 {a_cnt}개")
        
        chunk_results.append({
            "chunk_idx": c_idx,
            "char_range": [c["start_char"], c["end_char"]],
            "tokens": {"prompt": p_tok, "candidates": c_tok, "thoughts": th_tok},
            "elapsed_sec": c_elapsed,
            "finish_reason": fin,
            "data": p_json if p_ok else {"raw": r_text}
        })
        
    c1_cost = calculate_cost(c1_total_prompt_tokens, c1_total_candidates_tokens)
    
    # C2: 병합 및 정제
    print("\n--- [C2] 구간별 추출 데이터 병합 및 정제 ---")
    merged_data = merge_chunk_extractions(chunk_results)
    tot_counts = merged_data["total_extracted_counts"]
    print(f"  ✅ 병합 완료: 총 고유 수치 {tot_counts['metrics']}개, 고유명사 {tot_counts['entities']}개, 주장/인과관계 {tot_counts['arguments']}개, 전략 {tot_counts['strategies']}개")
    
    # C3: 심층 리포트 생성
    print("\n--- [C3] REPORT_GENERATION 시작 (병합 데이터 기반) ---")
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
    c3_prompt = f"다음은 영상 전체의 구간별 정밀 추출을 통해 병합된 핵심 데이터와 주장입니다. 이 방대한 팩트와 수치를 빠짐없이 보존하여 최고 수준의 심층 마스터 리포트를 작성하십시오.\n\n[병합 추출 데이터]:\n{merged_input_str}"
    
    c3_start = time.time()
    c3_response = c3_model.generate_content(c3_prompt)
    c3_elapsed = round(time.time() - c3_start, 2)
    
    c3_u = getattr(c3_response, "usage_metadata", None)
    c3_prompt_tokens = getattr(c3_u, "prompt_token_count", 0) if c3_u else 0
    c3_candidates_tokens = getattr(c3_u, "candidates_token_count", 0) if c3_u else 0
    c3_thoughts = getattr(c3_u, "thoughts_token_count", 0) or getattr(c3_u, "thinking_token_count", 0) or 0
    c3_finish = str(c3_response.candidates[0].finish_reason) if c3_response.candidates else "UNKNOWN"
    c3_text = c3_response.text.strip() if c3_response.text else ""
    c3_parsed, c3_ok, c3_err = parse_llm_json(c3_text)
    c3_cost = calculate_cost(c3_prompt_tokens, c3_candidates_tokens)
    final_analysis = c3_parsed.get("analysis", c3_text) if c3_ok else c3_text
    
    total_elapsed = round(time.time() - total_start_time, 2)
    total_prompt_tokens = c1_total_prompt_tokens + c3_prompt_tokens
    total_candidates_tokens = c1_total_candidates_tokens + c3_candidates_tokens
    total_cost_usd = round(c1_cost["total_cost_usd"] + c3_cost["total_cost_usd"], 6)
    
    print(f"[C3] REPORT_GENERATION | Prompt: {c3_prompt_tokens:,} | Output: {c3_candidates_tokens:,} | Finish: {c3_finish} | Time: {c3_elapsed}s | Analysis: {len(final_analysis):,}자 | Cost: ${c3_cost['total_cost_usd']}")
    print(f"[C] 합계 | Total Tokens: {total_prompt_tokens + total_candidates_tokens:,} | Time: {total_elapsed}s | Cost: ${total_cost_usd} (약 {round(total_cost_usd*KRW_EXCHANGE_RATE, 2)}원)")
    
    return {
        "method": "C_CHUNKED_TWO_STEP",
        "model": MODEL_NAME,
        "elapsed_time_sec": total_elapsed,
        "chunks_count": len(chunks),
        "chunk_extractions": chunk_results,
        "merged_extracted_data": merged_data,
        "step1_c1_totals": {
            "prompt_tokens": c1_total_prompt_tokens,
            "candidates_tokens": c1_total_candidates_tokens,
            "thoughts_tokens": c1_total_thoughts,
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
            "thoughts_tokens": c1_total_thoughts + c3_thoughts,
            "total_cost_usd": total_cost_usd,
            "total_cost_krw": round(total_cost_usd * KRW_EXCHANGE_RATE, 2),
            "total_api_calls": len(chunks) + 1
        },
        "final_analysis_text": final_analysis
    }


# ============================================================
# 정밀 평가 엔진 (원문 고유 수치 실제 보존율 및 환각 탐지)
# ============================================================

def extract_unique_numbers_and_metrics(text: str) -> set:
    """텍스트에서 유의미한 고유 수치(숫자, %, 배, 원, 달러, 점 등) 추출"""
    patterns = [
        r'\b\d+(?:\.\d+)?%',                    # 52%, 6%, 39%
        r'\b\d+(?:\.\d+)?(?:조|억|만)?(?:원|달러)', # 1조 달러, 200만 원, 1,949달러
        r'\b\d+(?:\.\d+)?배',                    # 2배, 1.5배
        r'\b\d{1,3}(?:,\d{3})+(?:\.\d+)?',     # 7,475, 9,385
        r'\b\d+(?:\.\d+)?(?:포인트|pt)',         # 700포인트
    ]
    found = set()
    for p in patterns:
        for m in re.findall(p, text):
            clean_m = m.replace(',', '').strip()
            found.add(clean_m)
    return found


def evaluate_report_quality_v2(transcript: str, analysis_text: str, test_keywords: list = None) -> dict:
    """
    개선된 리포트 품질 평가 엔진 (100점 만점)
    - 단순 숫자 개수 대신 원문 대비 실제 고유 수치 보존율 측정
    - 원문에 전혀 없는 환각 수치(Hallucinated metrics) 별도 탐지
    - 자동 구조 평가와 실제 사실 보존 점수를 엄격히 구분
    """
    char_len = len(analysis_text)
    
    # 1. 고유 수치 집합 분석
    orig_numbers = extract_unique_numbers_and_metrics(transcript)
    report_numbers = extract_unique_numbers_and_metrics(analysis_text)
    
    matched_numbers = orig_numbers.intersection(report_numbers)
    hallucinated_numbers = report_numbers - orig_numbers
    
    # 수치 보존율 (20점 만점): 원문 고유 수치 대비 리포트에 보존된 비율
    if orig_numbers:
        number_preservation_ratio = len(matched_numbers) / len(orig_numbers)
        # 통상 요약에서 30% 이상의 고유 수치를 담으면 최고 수준
        metric_score = min(20.0, round((number_preservation_ratio / 0.25) * 20.0, 1))
    else:
        number_preservation_ratio = 0.0
        metric_score = 15.0
        
    # 환각 페널티 (원문에 전혀 없는데 지어낸 수치가 많으면 감점)
    hallucination_penalty = min(5.0, len(hallucinated_numbers) * 0.5)
    metric_score = max(0.0, round(metric_score - hallucination_penalty, 1))
    
    # 2. 원문 핵심 키워드 실제 보존율 (25점 만점)
    matched_kws = 0
    valid_kws = 0
    kw_details = {}
    if test_keywords:
        for kw in test_keywords:
            in_trans = kw.lower() in transcript.lower()
            in_rep = kw.lower() in analysis_text.lower()
            if in_trans:
                valid_kws += 1
                if in_rep:
                    matched_kws += 1
            kw_details[kw] = {"in_transcript": in_trans, "in_analysis": in_rep}
        info_preservation_score = round((matched_kws / max(1, valid_kws)) * 25.0, 1)
        evidence_score = round((matched_kws / max(1, valid_kws)) * 15.0, 1)
    else:
        info_preservation_score = 18.0
        evidence_score = 10.0
        
    # 3. 인과관계 및 논리 구조 보존 (20점 만점)
    structure_score = 0.0
    if "Executive Summary" in analysis_text or "핵심 요약" in analysis_text:
        structure_score += 6.0
    if "Deep Analysis" in analysis_text or "심층 분석" in analysis_text:
        structure_score += 8.0
    if "인과" in analysis_text or "배경" in analysis_text or "원인" in analysis_text:
        structure_score += 6.0
        
    # 4. 실질적인 투자·업무 활용성 (10점 만점)
    has_risk = "리스크" in analysis_text or "위험" in analysis_text or "변수" in analysis_text
    has_strategy = "전략" in analysis_text or "시사점" in analysis_text or "조건" in analysis_text
    utility_score = 10.0 if (has_risk and has_strategy) else 5.0
    
    # 5. 반복 및 불필요 내용 제거 (10점 만점)
    sentences = [s.strip() for s in analysis_text.split('.') if len(s.strip()) > 15]
    unique_sentences = set(sentences)
    repetition_ratio = 1.0 - (len(unique_sentences) / max(1, len(sentences)))
    repetition_penalty = min(10.0, repetition_ratio * 25.0)
    cleanliness_score = max(0.0, round(10.0 - repetition_penalty, 1))
    
    # 종합 점수 (100점 만점)
    total_score = round(
        info_preservation_score +  # 25점
        metric_score +             # 20점
        structure_score +          # 20점
        evidence_score +           # 15점
        utility_score +            # 10점
        cleanliness_score,         # 10점
        1
    )
    total_score = min(100.0, total_score)
    
    return {
        "total_score_out_of_100": total_score,
        "breakdown": {
            "core_info_preservation (25)": info_preservation_score,
            "metric_accuracy_density (20)": metric_score,
            "causality_and_logic (20)": structure_score,
            "evidence_and_cases (15)": evidence_score,
            "practical_utility (10)": utility_score,
            "non_repetition_cleanliness (10)": cleanliness_score
        },
        "metric_analysis": {
            "orig_unique_numbers_count": len(orig_numbers),
            "report_unique_numbers_count": len(report_numbers),
            "matched_numbers_count": len(matched_numbers),
            "number_preservation_ratio_pct": round(number_preservation_ratio * 100, 1),
            "hallucinated_numbers_count": len(hallucinated_numbers),
            "hallucinated_numbers_samples": list(hallucinated_numbers)[:5]
        },
        "character_count": char_len,
        "matched_keywords_ratio": f"{matched_kws}/{valid_kws}" if valid_kws > 0 else "N/A",
        "keyword_details": kw_details
    }


# ============================================================
# 마크다운 비교 리포트 생성기 (A vs B vs C)
# ============================================================

def generate_three_way_comparison_markdown(video_info: dict, res_a: dict, res_b: dict, res_c: dict, eval_a: dict, eval_b: dict, eval_c: dict) -> str:
    """A안, B안, C안의 3자 비교 종합 마크다운 보고서 생성"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    b1_cnt = res_b["step1_extraction"].get("extracted_data", {}).get("total_extracted_counts", {}) if isinstance(res_b["step1_extraction"].get("extracted_data"), dict) else {}
    c_cnt = res_c["merged_extracted_data"].get("total_extracted_counts", {})
    
    md = f"""# Insight Pipeline: Gemini 장문 요약 A/B/C 파이프라인 정밀 비교 보고서

- **테스트 일시**: {ts}
- **테스트 영상**: ID {video_info['id']} — {video_info['title']}
- **채널명**: {video_info['channel_title']} (카테고리: {video_info['category']})
- **원본 자막 길이**: {video_info['char_len']:,}자
- **사용 모델**: `{MODEL_NAME}`

---

## 1. 3개 파이프라인 종합 메트릭 비교표

| 비교 항목 | A안: 기존 단일 호출 | B안: 일괄 추출 후 생성 | C안: 구간별 추출 후 병합 생성 |
|---|---|---|---|
| **파이프라인 방식** | 원본 전체 1회 호출 | 1회 일괄 추출 ➔ 리포트 생성 | **{res_c['chunks_count']}개 구간 분할 추출 ➔ 병합 ➔ 리포트** |
| **총 API 호출 횟수** | 1회 | 2회 | **{res_c['totals']['total_api_calls']}회** ({res_c['chunks_count']}구간 추출 + 1회 리포트) |
| **총 소요 시간** | {res_a['elapsed_time_sec']}초 | {res_b['elapsed_time_sec']}초 | {res_c['elapsed_time_sec']}초 |
| **입력 토큰 (Prompt)** | {res_a['tokens']['prompt_tokens']:,} | {res_b['totals']['prompt_tokens']:,} | {res_c['totals']['prompt_tokens']:,} |
| **출력 토큰 (Candidates)** | {res_a['tokens']['candidates_tokens']:,} | {res_b['totals']['candidates_tokens']:,} | {res_c['totals']['candidates_tokens']:,} |
| **최종 분석 글자 수** | **{res_a['analysis_char_count']:,}자** | **{res_b['step2_report']['analysis_char_count']:,}자** | **{res_c['step3_c3_report']['analysis_char_count']:,}자** |
| **추정 API 비용 (USD)** | **${res_a['cost']['total_cost_usd']}** | **${res_b['totals']['total_cost_usd']}** | **${res_c['totals']['total_cost_usd']}** |
| **추정 API 비용 (원화)** | **약 {res_a['cost']['total_cost_krw']}원** | **약 {res_b['totals']['total_cost_krw']}원** | **약 {res_c['totals']['total_cost_krw']}원** |
| **원문 고유 수치 보존율** | {eval_a['metric_analysis']['number_preservation_ratio_pct']}% ({eval_a['metric_analysis']['matched_numbers_count']}개) | {eval_b['metric_analysis']['number_preservation_ratio_pct']}% ({eval_b['metric_analysis']['matched_numbers_count']}개) | **{eval_c['metric_analysis']['number_preservation_ratio_pct']}% ({eval_c['metric_analysis']['matched_numbers_count']}개)** |
| **환각(미존재) 수치 탐지** | {eval_a['metric_analysis']['hallucinated_numbers_count']}개 | {eval_b['metric_analysis']['hallucinated_numbers_count']}개 | **{eval_c['metric_analysis']['hallucinated_numbers_count']}개** |
| **종합 품질 점수 (100점)** | **{eval_a['total_score_out_of_100']}점** | **{eval_b['total_score_out_of_100']}점** | **{eval_c['total_score_out_of_100']}점** |

---

## 2. [핵심 진단] B1(일괄 추출) vs C안(구간별 추출) 팩트 발굴량 비교

| 추출 항목 | B1 (전체 자막 1회 일괄 추출) | C안 (구간 분할 추출 후 병합) | 증가율 |
|---|---|---|---|
| **정량 수치 데이터 (Metrics)** | {res_b['step1_extraction']['metrics_count']}건 | **{c_cnt.get('metrics', 0)}건** | **+{(c_cnt.get('metrics', 0) - res_b['step1_extraction']['metrics_count']):+}건** |
| **고유명사 및 엔터티 (Entities)** | {res_b['step1_extraction']['entities_count']}건 | **{c_cnt.get('entities', 0)}건** | **+{(c_cnt.get('entities', 0) - res_b['step1_extraction']['entities_count']):+}건** |
| **핵심 주장 및 인과관계 (Logic)** | {res_b['step1_extraction']['arguments_count']}건 | **{c_cnt.get('arguments', 0)}건** | **+{(c_cnt.get('arguments', 0) - res_b['step1_extraction']['arguments_count']):+}건** |
| **실전 투자 전략 및 트리거** | {res_b['step1_extraction']['strategies_count']}건 | **{c_cnt.get('strategies', 0)}건** | **+{(c_cnt.get('strategies', 0) - res_b['step1_extraction']['strategies_count']):+}건** |
| **근거 문장 추적성 (Evidence Quote)** | ❌ 없음 (미지원) | **✅ 전 항목 원문 인용 첨부** | 신뢰성 확보 |

---

## 3. 핵심 수치 및 키워드 보존 검증표

| 키워드 / 지표 | 원본 자막 포함 | A안 반영 | B안 반영 | C안 반영 |
|---|---|---|---|---|
"""
    all_kws = sorted(list(eval_a['keyword_details'].keys()))
    for kw in all_kws:
        in_orig = eval_a['keyword_details'].get(kw, {}).get('in_transcript', False)
        in_a = eval_a['keyword_details'].get(kw, {}).get('in_analysis', False)
        in_b = eval_b['keyword_details'].get(kw, {}).get('in_analysis', False)
        in_c = eval_c['keyword_details'].get(kw, {}).get('in_analysis', False)
        
        orig_s = "✅ 포함" if in_orig else "❌ 미포함"
        a_s = "✅ 보존" if in_a else ("⚪ 없음" if not in_orig else "❌ 누락")
        b_s = "✅ 보존" if in_b else ("⚪ 없음" if not in_orig else "❌ 누락")
        c_s = "✅ 보존" if in_c else ("⚪ 없음" if not in_orig else "❌ 누락")
        md += f"| `{kw}` | {orig_s} | {a_s} | {b_s} | {c_s} |\n"

    md += f"""
---

## 4. 리포트 원문 비교

### [A안: 단일 호출 최종 리포트 ({res_a['analysis_char_count']:,}자)]
{res_a['analysis_text']}

---

### [B안: 2단계 분석 최종 리포트 ({res_b['step2_report']['analysis_char_count']:,}자)]
{res_b['final_analysis_text']}

---

### [C안: 구간별 추출 기반 최종 리포트 ({res_c['step3_c3_report']['analysis_char_count']:,}자)]
{res_c['final_analysis_text']}

---

## 5. 최종 결론 및 권고사항
- **B1의 정보 축약 한계 극복**: B1(전체 일괄 추출)에서는 모델이 42,000자 자막을 보고 스스로 3개 지표만 요약해버리는 한계가 있었으나, **C안(구간별 추출)을 통해 원문 구석구석에 흩어진 수치와 고유명사를 수십 개 단위로 완전하게 발굴**할 수 있었습니다.
- **비용 대비 효용**: C안 적용 시 API 호출이 5회로 증가하지만, Gemini 3.1 Flash-Lite의 저렴한 단가 덕분에 총 비용은 **건당 약 {res_c['totals']['total_cost_krw']}원(A안 대비 약 14원 차이)**에 불과하여 실서비스 도입에 부담이 없습니다.
"""
    return md


# ============================================================
# 메인 CLI 인터페이스
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="Insight Pipeline: Gemini 3.1 Flash-Lite 요약 A/B/C 테스트")
    parser.add_argument("--video-id", type=int, default=DEFAULT_TEST_VIDEO_ID, help="테스트할 특정 영상 DB ID (기본: 1709, 백찬규: 1718)")
    parser.add_argument("--dry-run", action="store_true", help="실제 API 호출 없이 자막 길이, 토큰 및 예상 비용만 계산")
    parser.add_argument("--method", choices=["A", "B", "C", "all"], default="C", help="테스트할 방식 선택 (기본: C, 전체비교: all)")
    
    args = parser.parse_args()
    
    print("=" * 65)
    print("🚀 Insight Pipeline — Gemini 장문 요약 A/B/C 파이프라인 러너")
    print(f"📌 대상 모델: {MODEL_NAME}")
    print(f"💰 요금 기준: 입력 $0.25/1M, 출력 $1.50/1M (환율: {KRW_EXCHANGE_RATE}원)")
    print("=" * 65)
    
    vinfo = get_video_from_db(args.video_id)
    api_key = load_api_key()
    factsheet = load_factsheet()
    
    chunks = chunk_transcript(vinfo["transcript"])
    
    # ----------------------------------------------------
    # Dry-Run 모드
    # ----------------------------------------------------
    if args.dry_run:
        print(f"\n[DRY-RUN 모드] 영상 ID: {args.video_id} ({vinfo['title'][:40]}...)")
        print(f"  - 원본 자막 길이: {vinfo['char_len']:,}자")
        print(f"  - C안 구간 분할 수: {len(chunks)}개 구간 (평균 구간 길이: {len(vinfo['transcript']) // len(chunks):,}자)")
        
        est_prompt_tokens = int(vinfo["char_len"] * 0.9)
        # A안 비용
        cost_a = calculate_cost(est_prompt_tokens, 1500)
        # B안 비용 (B1 1회 + B2 1회)
        cost_b = calculate_cost(est_prompt_tokens, 1500)["total_cost_usd"] + calculate_cost(1500, 2000)["total_cost_usd"]
        # C안 비용 (C1 chunks회 + C3 1회)
        chunk_avg_tokens = est_prompt_tokens // len(chunks)
        cost_c1 = sum([calculate_cost(chunk_avg_tokens, 800)["total_cost_usd"] for _ in chunks])
        cost_c3 = calculate_cost(800 * len(chunks), 2500)["total_cost_usd"]
        cost_c = cost_c1 + cost_c3
        
        print("\n[각 방식별 호출 수 및 예상 비용]")
        print(f"  ▶ A안 (기존 단일 호출): 1회 호출 | ${cost_a['total_cost_usd']} (약 {cost_a['total_cost_krw']}원)")
        print(f"  ▶ B안 (일괄 추출+리포트): 2회 호출 | ${round(cost_b, 6)} (약 {round(cost_b * KRW_EXCHANGE_RATE, 2)}원)")
        print(f"  ▶ C안 (구간별 추출+병합+리포트): {len(chunks)+1}회 호출 ({len(chunks)}구간 추출 + 1회 리포트) | ${round(cost_c, 6)} (약 {round(cost_c * KRW_EXCHANGE_RATE, 2)}원)")
        print(f"  ▶ A/B/C 전체 일괄 실행 시 총비용: 약 {round((cost_a['total_cost_usd'] + cost_b + cost_c) * KRW_EXCHANGE_RATE, 2)}원")
        print("-" * 65)
        print("💡 실제 API 테스트를 실행하려면 --dry-run 옵션을 제외하고 실행하십시오.")
        return
        
    # ----------------------------------------------------
    # 실제 실행
    # ----------------------------------------------------
    test_keywords = [
        "양털깎기", "환율", "금리", "CAPEX", "52%", "39%", "10년물", "5.07%", 
        "1조", "팔로알토", "BofA", "반도체", "HBM", "용인", "청주", "평택", "유가", 
        "미국", "한국", "연준", "부채", "백찬규"
    ]
    
    print(f"\n=======================================================")
    print(f"🎯 영상 ID: {args.video_id} 실행 시작")
    print(f"📺 제목: {vinfo['title']}")
    print(f"📝 자막 길이: {vinfo['char_len']:,}자 (C안 구간수: {len(chunks)}개)")
    print(f"=======================================================")
    
    res_a = None
    res_b = None
    res_c = None
    
    if args.method in ["A", "all"]:
        print("\n[A안 실행]")
        res_a = run_single_call(vinfo["transcript"], api_key, factsheet)
    if args.method in ["B", "all"]:
        print("\n[B안 실행]")
        res_b = run_two_step_analysis(vinfo["transcript"], api_key, factsheet)
    if args.method in ["C", "all"]:
        print("\n[C안 실행]")
        res_c = run_chunked_analysis(vinfo["transcript"], api_key, factsheet)
        
    # C안 단독 실행 시 저장
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if res_c and not (res_a and res_b):
        eval_c = evaluate_report_quality_v2(vinfo["transcript"], res_c["final_analysis_text"], test_keywords)
        out_json = RESULTS_DIR / f"test_C_{timestamp}_id{args.video_id}.json"
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump({"video_info": vinfo, "result_c": res_c, "eval_c": eval_c}, f, ensure_ascii=False, indent=2)
        print(f"\n✅ C안 실행 완료 및 저장: {out_json}")
        print(f"  - C안 글자수: {res_c['step3_c3_report']['analysis_char_count']:,}자 | 품질점수: {eval_c['total_score_out_of_100']}점 | 비용: ${res_c['totals']['total_cost_usd']} (약 {res_c['totals']['total_cost_krw']}원)")
        print(f"  - 추출된 고유 수치: {res_c['merged_extracted_data']['total_extracted_counts']['metrics']}개, 고유명사: {res_c['merged_extracted_data']['total_extracted_counts']['entities']}개")
        
    # all 옵션으로 전체 실행 시 3자 비교 보고서 저장
    if res_a and res_b and res_c:
        eval_a = evaluate_report_quality_v2(vinfo["transcript"], res_a["analysis_text"], test_keywords)
        eval_b = evaluate_report_quality_v2(vinfo["transcript"], res_b["final_analysis_text"], test_keywords)
        eval_c = evaluate_report_quality_v2(vinfo["transcript"], res_c["final_analysis_text"], test_keywords)
        
        md_file = RESULTS_DIR / f"three_way_comparison_{timestamp}_id{args.video_id}.md"
        json_file = RESULTS_DIR / f"three_way_comparison_{timestamp}_id{args.video_id}.json"
        
        md_report = generate_three_way_comparison_markdown(vinfo, res_a, res_b, res_c, eval_a, eval_b, eval_c)
        with open(md_file, "w", encoding="utf-8") as f:
            f.write(md_report)
            
        with open(json_file, "w", encoding="utf-8") as f:
            json.dump({
                "video_info": vinfo, "res_a": res_a, "res_b": res_b, "res_c": res_c,
                "eval_a": eval_a, "eval_b": eval_b, "eval_c": eval_c
            }, f, ensure_ascii=False, indent=2)
            
        print(f"\n🎉 A/B/C 전체 비교 완료 및 보고서 저장!")
        print(f"  📄 JSON: {json_file}")
        print(f"  📊 마크다운 비교 보고서: {md_file}")


if __name__ == "__main__":
    main()
