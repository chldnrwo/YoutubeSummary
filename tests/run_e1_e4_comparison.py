# -*- coding: utf-8 -*-
"""
run_e1_e4_comparison.py
=============================================================================
A+ 2차 프롬프트 기반 차세대 모델 (E1~E4) 단일 호출 공정 비교 평가
- SDK: 신규 공식 google-genai SDK
- 모델 및 Thinking 설정:
  * E1: gemini-3.1-flash-lite / ThinkingLevel.MINIMAL
  * E2: gemini-3.1-flash-lite / ThinkingLevel.MEDIUM
  * E3: gemini-3.5-flash-lite / ThinkingLevel.MEDIUM
  * E4: gemini-3.8-flash / ThinkingLevel.MEDIUM
- 사전 확정 Ground Truth(GT01~GT10 및 4대 주제) 기준 의미 단위 정밀 평가
- 실제 입력, 출력, Thinking 토큰 및 finish_reason 전수 기록
- 월 10달러 예산 기준 처리량 및 3.8 Flash 2027년 인상 후 비용 동시 산출
=============================================================================
"""

import os
import sys
import json
import sqlite3
import time
import re
from typing import Dict, Any, List, Tuple
from google import genai
from google.genai import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.pipeline_a_plus import A_PLUS_SYSTEM_PROMPT_V2
from tests.load_test_transcripts import get_transcript_for_test

USD_KRW_RATE = 1350.0

# 공식 요금표 (2026년 기준 1M 토큰당 USD)
PRICING_TABLE = {
    "gemini-3.1-flash-lite": {"in": 0.25, "out": 1.50},
    "gemini-3.5-flash-lite": {"in": 0.15, "out": 0.60},
    "gemini-3.8-flash": {"in": 0.10, "out": 0.40}, # 2026 프로모션
    "gemini-3.8-flash-post2027": {"in": 0.30, "out": 1.20} # 2027년 1월 인상 후
}

def calc_cost(model_key: str, in_tok: int, out_tok: int) -> Tuple[float, float]:
    p = PRICING_TABLE.get(model_key, {"in": 0.25, "out": 1.50})
    usd = (in_tok * p["in"] / 1000000.0) + (out_tok * p["out"] / 1000000.0)
    krw = usd * USD_KRW_RATE
    return usd, krw

def load_config() -> str:
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config.json')
    with open(cfg_path, 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    return cfg.get('GOOGLE_API_KEY')

# =============================================================================
# 사전 확정된 4대 주제 및 10대 Ground Truth 정밀 평가 함수
# =============================================================================
def evaluate_knowledge_base(body_text: str, gt_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    # 1. 4대 주요 주제 보존 여부
    theme_results = {
        "Theme 1 (거시 금리·유가와 EPS 성장의 할인율 역설)": ("국채" in body_text or "금리" in body_text) and ("EPS" in body_text or "성장" in body_text or "할인율" in body_text),
        "Theme 2 (빅테크 AI CAPEX 설비투자 강도 및 지속성)": ("CAPEX" in body_text or "설비투자" in body_text or "투자" in body_text) and ("8.9" in body_text or "9%" in body_text or "엔비디아" in body_text),
        "Theme 3 (메모리 3사 HBM 증설 편중 및 낸드 공급 제한)": "HBM" in body_text and ("낸드" in body_text or "NAND" in body_text) and ("제한" in body_text or "쇼티지" in body_text or "부족" in body_text or "편중" in body_text),
        "Theme 4 (비트 단위에서 토큰 단위 경제로 패러다임 시프트)": "토큰" in body_text and ("비트" in body_text or "패러다임" in body_text or "단위" in body_text or "경제" in body_text)
    }
    themes_preserved = sum(1 for v in theme_results.values() if v)
    theme_pct = (themes_preserved / len(theme_results)) * 100.0

    # 2. GT 10대 항목 의미 단위 정밀 평가
    gt_eval = []
    strict_count = 0
    loose_count = 0

    for gt in gt_list:
        gid = gt["gt_id"]
        val = gt["value"]
        ent = gt["entity"]
        name = gt["metric_name"]

        strict = False
        loose = False
        verdict = ""

        if gid == "GT01": # 엔비디아 일일 2.29%
            loose = "2.29" in body_text
            strict = loose and "엔비디아" in body_text
            verdict = "엔비디아 일일 상승률 2.29% 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT02": # 마이크론 일일 4.8%
            loose = "4.8" in body_text
            strict = loose and "마이크론" in body_text
            verdict = "마이크론 일일 상승률 4.8% 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT03": # 엔비디아 마진율 66%
            loose = "66" in body_text
            strict = loose and ("마진" in body_text or "이익률" in body_text or "매출총이익" in body_text)
            verdict = "엔비디아 마진율 66% 수익성 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT04": # 매출 대비 CAPEX 8.9~9%
            loose = "8.9" in body_text or "9%" in body_text
            strict = ("8.9" in body_text or "9%" in body_text) and ("CAPEX" in body_text or "설비투자" in body_text or "매출" in body_text)
            verdict = "매출 대비 CAPEX 8.9~9% 설비투자 강도 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT05": # BofA 목표가 320달러
            loose = "320" in body_text or "300" in body_text
            strict = "320" in body_text and ("목표" in body_text or "상향" in body_text or "BofA" in body_text or "뱅크" in body_text)
            verdict = "엔비디아 목표주가 320달러 상향 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT06": # 국채 4.48%
            loose = "4.48" in body_text
            strict = loose and ("국채" in body_text or "10년물" in body_text or "금리" in body_text)
            verdict = "10년물 국채 4.48% 할인율 환경 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT07": # 팔로알토 200일선
            loose = "팔로알토" in body_text or "200일" in body_text
            strict = "팔로알토" in body_text and ("200일" in body_text or "돌파" in body_text or "이동평균" in body_text)
            verdict = "팔로알토 네트웍스 200일 이평선 돌파 맥락 일치" if strict else ("단어만 존재" if loose else "누락")
        elif gid == "GT08": # HBM 편중 / 낸드 제한
            loose = "HBM" in body_text and ("낸드" in body_text or "NAND" in body_text)
            strict = loose and ("제한" in body_text or "부족" in body_text or "쇼티지" in body_text or "편중" in body_text)
            verdict = "HBM 증설 편중으로 인한 낸드 공급 제한 인과관계 일치" if strict else ("단어만 존재" if loose else "누락")
        elif gid == "GT09": # 토큰 패러다임 전환
            loose = "토큰" in body_text
            strict = loose and ("비트" in body_text or "패러다임" in body_text or "단위" in body_text or "경제" in body_text)
            verdict = "비트 단위에서 토큰 단위 패러다임 전환 일치" if strict else ("단어만 존재" if loose else "누락")
        elif gid == "GT10": # 마이크론 181%
            loose = "181" in body_text
            strict = loose and "마이크론" in body_text
            verdict = "마이크론 연간 상승률 181% 일치" if strict else ("숫자만 존재" if loose else "누락")

        if strict: strict_count += 1
        if loose: loose_count += 1

        gt_eval.append({
            "gt_id": gid,
            "entity": ent,
            "name": name,
            "value": val,
            "strict_match": strict,
            "loose_match": loose,
            "verdict": verdict
        })

    # 3. 중복 및 왜곡 검출
    words = re.findall(r'[가-힣a-zA-Z0-9]+', body_text)
    seen = set()
    dup_cnt = 0
    for i in range(len(words) - 2):
        g = (words[i], words[i+1], words[i+2])
        if g in seen: dup_cnt += 1
        else: seen.add(g)
    rep_rate = (dup_cnt / max(1, len(words))) * 100.0

    roleplay_terms = [kw for kw in ["최고 권위", "리서치 헤드", "당사 리서치", "본 보고서는", "투자권유", "안내드립니다"] if kw in body_text]
    distortion_terms = [kw for kw in ["영업손실"] if kw in body_text]

    return {
        "themes_preserved": themes_preserved,
        "themes_total": len(theme_results),
        "theme_preservation_pct": theme_pct,
        "theme_details": theme_results,
        "strict_gt_count": strict_count,
        "loose_gt_count": loose_count,
        "strict_gt_pct": (strict_count / len(gt_list)) * 100.0,
        "loose_gt_pct": (loose_count / len(gt_list)) * 100.0,
        "repetition_rate": rep_rate,
        "roleplay_count": len(roleplay_terms),
        "distortion_count": len(distortion_terms),
        "gt_details": gt_eval
    }

def run_e1_e4_experiment(target_video_id: str = "ID_861", custom_txt_file: str = "eWbLdwLtixU.txt"):
    api_key = load_config()
    client = genai.Client(api_key=api_key)

    # 1. 자막 로드
    transcript = None
    source_desc = ""
    custom_path = os.path.join('tests', 'transcripts', custom_txt_file)
    if os.path.exists(custom_path):
        with open(custom_path, 'r', encoding='utf-8') as f:
            transcript = f.read().strip()
        source_desc = f"사용자 첨부 파일 직접 로드 ({custom_path}, {len(transcript):,}자)"
        current_test_name = "eWbLdwLtixU"
    else:
        conn = sqlite3.connect('insights.db')
        c = conn.cursor()
        c.execute("SELECT id, video_id, title, channel_title, length(transcript), transcript FROM insights WHERE id = 861")
        row = c.fetchone()
        conn.close()
        transcript = row[5]
        source_desc = f"ID 861 DB 로드 ([{row[3]}] {row[2]}, 자막 {len(transcript):,}자)"
        current_test_name = "ID_861"

    print("="*75)
    print(f"🚀 [A+ 2차 단일 호출 공정 비교 실험] E1 ~ E4 모델 전수 검증")
    print(f"📌 대상 자막: {source_desc}")
    print("="*75)

    with open('tests/results/id861_ground_truth.json', 'r', encoding='utf-8') as f:
        gt_list = json.load(f)

    experiments = [
        ("E1", "gemini-3.1-flash-lite", types.ThinkingLevel.MINIMAL, "gemini-3.1-flash-lite"),
        ("E2", "gemini-3.1-flash-lite", types.ThinkingLevel.MEDIUM, "gemini-3.1-flash-lite"),
        ("E3", "gemini-3.5-flash-lite", types.ThinkingLevel.MEDIUM, "gemini-3.5-flash-lite"),
        ("E4", "gemini-3.8-flash", types.ThinkingLevel.MEDIUM, "gemini-3.8-flash")
    ]

    all_results = {}

    for code, model_id, think_level, price_key in experiments:
        print(f"\n▶ [{code}] 모델: {model_id} | Thinking: {think_level} 실행 중...")
        cfg = types.GenerateContentConfig(
            temperature=0.1,
            max_output_tokens=8192,
            system_instruction=A_PLUS_SYSTEM_PROMPT_V2,
            thinking_config=types.ThinkingConfig(
                thinking_level=think_level,
                include_thoughts=True
            )
        )
        user_prompt = f"다음 영상 자막 원문을 정밀 분석하여, 지침에 따라 영상의 모든 정보와 수치를 누락 없이 온전히 담아낸 고밀도 지식 베이스를 구축하십시오.\n\n[영상 자막 전문]:\n{transcript}"

        t0 = time.time()
        resp = client.models.generate_content(
            model=model_id,
            contents=user_prompt,
            config=cfg
        )
        elapsed = time.time() - t0

        body_text = resp.text.strip() if resp.text else ""
        usage = resp.usage_metadata
        in_tok = getattr(usage, 'prompt_token_count', 0)
        out_tok = getattr(usage, 'candidates_token_count', 0)
        think_tok = getattr(usage, 'thinking_token_count', 0) if hasattr(usage, 'thinking_token_count') else 0
        finish_reason = resp.candidates[0].finish_reason if resp.candidates else "UNKNOWN"

        # 비용 산출
        usd_cost, krw_cost = calc_cost(price_key, in_tok, out_tok)
        post2027_usd, post2027_krw = (calc_cost("gemini-3.8-flash-post2027", in_tok, out_tok) if code == "E4" else (usd_cost, krw_cost))

        # 월 10달러 예산 기준 처리량
        monthly_capacity = int(10.0 / usd_cost) if usd_cost > 0 else 0
        post2027_capacity = int(10.0 / post2027_usd) if post2027_usd > 0 else 0

        # 품질 평가
        eval_metrics = evaluate_knowledge_base(body_text, gt_list)

        print(f"  ✅ [{code}] 완료 | 소요: {elapsed:.2f}s | 토큰: 입력 {in_tok:,}, 출력 {out_tok:,} (Thinking: {think_tok:,}) | finish: {finish_reason}")
        print(f"  - 비용: 건당 ${usd_cost:.6f} ({krw_cost:.2f}원) | 월 $10 예산 처리량: 약 {monthly_capacity:,}편")
        if code == "E4":
            print(f"    * 2027년 인상 후 비용: 건당 ${post2027_usd:.6f} ({post2027_krw:.2f}원) | 인상 후 월 처리량: 약 {post2027_capacity:,}편")
        print(f"  - 4대 주요 주제 보존율: {eval_metrics['theme_preservation_pct']:.1f}% ({eval_metrics['themes_preserved']}/{eval_metrics['themes_total']})")
        print(f"  - 엄격 GT 보존율: {eval_metrics['strict_gt_pct']:.1f}% ({eval_metrics['strict_gt_count']}/10) | 단순 포함: {eval_metrics['loose_gt_pct']:.1f}%")
        print(f"  - 본문 글자 수: {len(body_text):,}자 (예상 토큰: {int(len(body_text)/1.8):,}) | 중복률: {eval_metrics['repetition_rate']:.2f}%")

        all_results[code] = {
            "code": code,
            "model_id": model_id,
            "thinking_level": str(think_level),
            "elapsed_sec": elapsed,
            "tokens": {
                "prompt_tokens": in_tok,
                "candidates_tokens": out_tok,
                "thinking_tokens": think_tok,
                "total_tokens": in_tok + out_tok,
                "gpt_estimated_tokens": int(len(body_text) / 1.8)
            },
            "finish_reason": str(finish_reason),
            "cost": {
                "usd_per_video": usd_cost,
                "krw_per_video": krw_cost,
                "monthly_capacity_at_10usd": monthly_capacity,
                "post2027_usd": post2027_usd,
                "post2027_krw": post2027_krw,
                "post2027_monthly_capacity": post2027_capacity
            },
            "evaluation": eval_metrics,
            "body_text": body_text
        }

    out_file = os.path.join('tests', 'results', f'e1_e4_comparison_{time.strftime("%Y%m%d_%H%M%S")}_{current_test_name}.json')
    with open(out_file, 'w', encoding='utf-8') as f:
        json.dump(all_results, f, ensure_ascii=False, indent=2)
    print(f"\n💾 E1~E4 실험 결과 JSON 저장 완료: {out_file}")
    return all_results

if __name__ == "__main__":
    run_e1_e4_experiment()
