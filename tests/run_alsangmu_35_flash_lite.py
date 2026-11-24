# -*- coding: utf-8 -*-
"""
tests/run_alsangmu_35_flash_lite.py
=============================================================================
알상무 영상(eWbLdwLtixU) 대상 Gemini 3.5 Flash-Lite 단일 호출 평가 (1회 전용)
- 모델: gemini-3.5-flash-lite
- Thinking: ThinkingLevel.MEDIUM (include_thoughts=True)
- 프롬프트: A_PLUS_SYSTEM_PROMPT_V2
- 공식 단가: In $0.30 / 1M, Out $2.50 / 1M, 환율 1,350원
- usage_metadata 전수 기록
=============================================================================
"""

import os
import sys
import json
import time
from typing import Dict, Any, Tuple
from google import genai
from google.genai import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.pipeline_a_plus import A_PLUS_SYSTEM_PROMPT_V2

USD_KRW_RATE = 1350.0

PRICE_35 = {"in": 0.30, "out": 2.50}

def calc_cost(in_tok: int, cand_tok: int, think_tok: int) -> Tuple[float, float, int]:
    billable_out = cand_tok + think_tok
    usd = (in_tok * PRICE_35["in"] / 1000000.0) + (billable_out * PRICE_35["out"] / 1000000.0)
    krw = usd * USD_KRW_RATE
    return usd, krw, billable_out

def main():
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config.json')
    with open(cfg_path, 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    api_key = cfg.get('GOOGLE_API_KEY')
    client = genai.Client(api_key=api_key)

    alsangmu_path = os.path.join('tests', 'transcripts', 'eWbLdwLtixU.txt')
    with open(alsangmu_path, 'r', encoding='utf-8') as f:
        transcript = f.read().strip()

    print("="*75)
    print("🚀 [최종 단일 호출 실측] 알상무 영상 대상 Gemini 3.5 Flash-Lite")
    print(f"📌 자막 길이: {len(transcript):,}자")
    print("="*75)

    cfg = types.GenerateContentConfig(
        temperature=0.1,
        max_output_tokens=8192,
        system_instruction=A_PLUS_SYSTEM_PROMPT_V2,
        thinking_config=types.ThinkingConfig(
            thinking_level=types.ThinkingLevel.MEDIUM,
            include_thoughts=True
        )
    )
    user_prompt = f"다음 영상 자막 원문을 정밀 분석하여, 지침에 따라 영상의 모든 정보와 수치를 누락 없이 온전히 담아낸 고밀도 지식 베이스를 구축하십시오.\n\n[영상 자막 전문]:\n{transcript}"

    t0 = time.time()
    resp = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=user_prompt,
        config=cfg
    )
    elapsed = time.time() - t0

    body_text = resp.text.strip() if resp.text else ""
    usage = resp.usage_metadata

    prompt_tokens = getattr(usage, 'prompt_token_count', 0) or 0
    candidates_tokens = getattr(usage, 'candidates_token_count', 0) or 0
    thoughts_tokens = getattr(usage, 'thoughts_token_count', 0) or 0
    cached_tokens = getattr(usage, 'cached_content_token_count', 0) or 0
    total_tokens = getattr(usage, 'total_token_count', 0) or (prompt_tokens + candidates_tokens + thoughts_tokens)
    model_version = getattr(resp, 'model_version', "gemini-3.5-flash-lite") or "gemini-3.5-flash-lite"
    finish_reason = resp.candidates[0].finish_reason if resp.candidates else "UNKNOWN"

    usd_cost, krw_cost, billable_out = calc_cost(prompt_tokens, candidates_tokens, thoughts_tokens)
    monthly_capacity = int(10.0 / usd_cost) if usd_cost > 0 else 0

    print(f"\n✅ 완료 | 소요 시간: {elapsed:.2f}초")
    print(f"📊 토큰 현황: In {prompt_tokens:,}, Out {candidates_tokens:,}, Think {thoughts_tokens:,}, Total {total_tokens:,}")
    print(f"💰 비용: 건당 ${usd_cost:.6f} ({krw_cost:.2f}원) | 월 $10 예산 처리량: {monthly_capacity:,}편")
    print(f"📝 본문 글자 수: {len(body_text):,}자 | finish_reason: {finish_reason}")

    # 결과 파일 저장
    md_out = os.path.join('tests', 'results', 'E3_ALSANGMU_35_flash_lite_generated_report.md')
    with open(md_out, 'w', encoding='utf-8') as f:
        f.write(body_text)
    print(f"💾 전문 Markdown 저장 완료: {md_out}")

    res_data = {
        "model_id": "gemini-3.5-flash-lite",
        "thinking_level": "ThinkingLevel.MEDIUM",
        "elapsed_sec": elapsed,
        "usage_metadata": {
            "prompt_token_count": prompt_tokens,
            "candidates_token_count": candidates_tokens,
            "thoughts_token_count": thoughts_tokens,
            "cached_content_token_count": cached_tokens,
            "total_token_count": total_tokens,
            "model_version": model_version,
            "billable_output_tokens": billable_out
        },
        "cost": {
            "usd_per_video": usd_cost,
            "krw_per_video": krw_cost,
            "monthly_capacity_at_10usd": monthly_capacity
        },
        "finish_reason": str(finish_reason),
        "body_text": body_text
    }

    json_out = os.path.join('tests', 'results', 'alsangmu_35_flash_lite_result.json')
    with open(json_out, 'w', encoding='utf-8') as f:
        json.dump(res_data, f, ensure_ascii=False, indent=2)
    print(f"💾 JSON 메타데이터 저장 완료: {json_out}")

if __name__ == "__main__":
    main()
