# -*- coding: utf-8 -*-
"""
tests/run_comprehensive_evaluation.py
=============================================================================
A+ 2차 프롬프트 기반 모델별 단일 호출 공정 종합 평가
- 모델 및 설정:
  * E1: gemini-3.1-flash-lite / ThinkingLevel.MINIMAL
  * E2: gemini-3.1-flash-lite / ThinkingLevel.MEDIUM
  * E3: gemini-3.5-flash-lite / ThinkingLevel.MEDIUM
  * E4: gemini-3.8-flash / ThinkingLevel.MEDIUM
  * E5: gemini-3.1-flash-lite / ThinkingLevel.HIGH
  * E6: gemini-3.8-flash / ThinkingLevel.LOW
- 공식 단가 (1M 토큰당 USD):
  * 3.1 Flash-Lite: in $0.25 / out $1.50
  * 3.5 Flash-Lite: in $0.30 / out $2.50
  * 3.8 Flash (2026 프로모션): in $0.75 / out $3.75
  * 3.8 Flash (2027년 인상 후): in $1.50 / out $7.50
- usage_metadata 전수 기록:
  prompt_token_count, candidates_token_count, thoughts_token_count,
  cached_content_token_count, total_token_count, model_version
- 출력 과금 토큰 = candidates_token_count + (thoughts_token_count or 0)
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

USD_KRW_RATE = 1350.0

# 사용자 제공 공식 API 단가 (1M 토큰당 USD)
PRICING_TABLE = {
    "gemini-3.1-flash-lite": {"in": 0.25, "out": 1.50},
    "gemini-3.5-flash-lite": {"in": 0.30, "out": 2.50},
    "gemini-3.8-flash": {"in": 0.75, "out": 3.75}, # 2026 프로모션
    "gemini-3.8-flash-post2027": {"in": 1.50, "out": 7.50} # 2027년 1월 인상 후
}

def calc_cost(model_key: str, in_tok: int, cand_tok: int, think_tok: int) -> Tuple[float, float, int]:
    """
    출력 토큰은 candidates_token_count와 thoughts_token_count를 모두 포함하여 계산
    """
    p = PRICING_TABLE.get(model_key, {"in": 0.25, "out": 1.50})
    total_billable_out = cand_tok + think_tok
    usd = (in_tok * p["in"] / 1000000.0) + (total_billable_out * p["out"] / 1000000.0)
    krw = usd * USD_KRW_RATE
    return usd, krw, total_billable_out

def load_config() -> str:
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config.json')
    with open(cfg_path, 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    return cfg.get('GOOGLE_API_KEY')

def evaluate_id861(body_text: str, gt_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    theme_results = {
        "Theme 1 (거시 금리·유가와 EPS 성장의 할인율 역설)": ("국채" in body_text or "금리" in body_text) and ("EPS" in body_text or "성장" in body_text or "할인율" in body_text),
        "Theme 2 (빅테크 AI CAPEX 설비투자 강도 및 지속성)": ("CAPEX" in body_text or "설비투자" in body_text or "투자" in body_text) and ("8.9" in body_text or "9%" in body_text or "엔비디아" in body_text),
        "Theme 3 (메모리 3사 HBM 증설 편중 및 낸드 공급 제한)": "HBM" in body_text and ("낸드" in body_text or "NAND" in body_text) and ("제한" in body_text or "쇼티지" in body_text or "부족" in body_text or "편중" in body_text),
        "Theme 4 (비트 단위에서 토큰 단위 경제로 패러다임 시프트)": "토큰" in body_text and ("비트" in body_text or "패러다임" in body_text or "단위" in body_text or "경제" in body_text)
    }
    themes_preserved = sum(1 for v in theme_results.values() if v)
    theme_pct = (themes_preserved / len(theme_results)) * 100.0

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

        if gid == "GT01":
            loose = "2.29" in body_text
            strict = loose and "엔비디아" in body_text
            verdict = "엔비디아 일일 상승률 2.29% 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT02":
            loose = "4.8" in body_text
            strict = loose and "마이크론" in body_text
            verdict = "마이크론 일일 상승률 4.8% 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT03":
            loose = "66" in body_text
            strict = loose and ("마진" in body_text or "이익률" in body_text or "매출총이익" in body_text)
            verdict = "엔비디아 마진율 66% 수익성 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT04":
            loose = "8.9" in body_text or "9%" in body_text
            strict = ("8.9" in body_text or "9%" in body_text) and ("CAPEX" in body_text or "설비투자" in body_text or "매출" in body_text)
            verdict = "매출 대비 CAPEX 8.9~9% 설비투자 강도 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT05":
            loose = "320" in body_text or "300" in body_text
            strict = "320" in body_text and ("목표" in body_text or "상향" in body_text or "BofA" in body_text or "뱅크" in body_text)
            verdict = "엔비디아 목표주가 320달러 상향 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT06":
            loose = "4.48" in body_text
            strict = loose and ("국채" in body_text or "10년물" in body_text or "금리" in body_text)
            verdict = "10년물 국채 4.48% 할인율 환경 맥락 일치" if strict else ("숫자만 존재" if loose else "누락")
        elif gid == "GT07":
            loose = "팔로알토" in body_text or "200일" in body_text
            strict = "팔로알토" in body_text and ("200일" in body_text or "돌파" in body_text or "이동평균" in body_text)
            verdict = "팔로알토 네트웍스 200일 이평선 돌파 맥락 일치" if strict else ("단어만 존재" if loose else "누락")
        elif gid == "GT08":
            loose = "HBM" in body_text and ("낸드" in body_text or "NAND" in body_text)
            strict = loose and ("제한" in body_text or "부족" in body_text or "쇼티지" in body_text or "편중" in body_text)
            verdict = "HBM 증설 편중으로 인한 낸드 공급 제한 인과관계 일치" if strict else ("단어만 존재" if loose else "누락")
        elif gid == "GT09":
            loose = "토큰" in body_text
            strict = loose and ("비트" in body_text or "패러다임" in body_text or "단위" in body_text or "경제" in body_text)
            verdict = "비트 단위에서 토큰 단위 패러다임 전환 일치" if strict else ("단어만 존재" if loose else "누락")
        elif gid == "GT10":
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

def evaluate_alsangmu(body_text: str) -> Dict[str, Any]:
    """
    알상무 영상(eWbLdwLtixU) 9대 핵심 검증 항목 평가
    """
    checks = [
        {
            "id": "AS01",
            "name": "구글 TPU 및 빅테크 자체 칩 개발",
            "condition": ("TPU" in body_text or "자체 칩" in body_text or "자체칩" in body_text or "ASIC" in body_text) and ("구글" in body_text or "Google" in body_text or "빅테크" in body_text),
            "description": "구글 TPU 등 빅테크의 자체 가속기 개발 및 엔비디아 의존도 탈피 시도 보존"
        },
        {
            "id": "AS02",
            "name": "켄 그리핀(시타델) 10월 13일 매도(숏) 발언",
            "condition": ("그리핀" in body_text or "시타델" in body_text or "켄그리핀" in body_text or "헤지펀드" in body_text) and ("매도" in body_text or "숏" in body_text or "전망" in body_text or "10월" in body_text),
            "description": "헤지펀드 시타델 켄 그리핀의 연말 매도/숏 포지션 및 경고 발언 보존"
        },
        {
            "id": "AS03",
            "name": "국내 반도체(삼성/하이닉스) 실적 20~30% 하향",
            "condition": ("20" in body_text or "30" in body_text or "20~30" in body_text or "20-30" in body_text) and ("삼성" in body_text or "하이닉스" in body_text or "국내" in body_text or "한국" in body_text) and ("하향" in body_text or "감소" in body_text or "하락" in body_text or "실적" in body_text),
            "description": "엔비디아 부진 시 국내 반도체(삼성전자, SK하이닉스) 실적 20~30% 하향 가능성 보존"
        },
        {
            "id": "AS04",
            "name": "데이터센터 규제와 빅테크 독점 강화",
            "condition": ("데이터센터" in body_text or "전력" in body_text or "원전" in body_text) and ("규제" in body_text or "독점" in body_text or "빅테크" in body_text or "진입장벽" in body_text),
            "description": "데이터센터 규제, 전력 부족 및 빅테크 독점 강화 인과관계 보존"
        },
        {
            "id": "AS05",
            "name": "크리스마스 랠리 가능성",
            "condition": ("크리스마스" in body_text or "산타" in body_text or "연말" in body_text) and ("랠리" in body_text or "반등" in body_text or "상승" in body_text or "11월" in body_text or "12월" in body_text),
            "description": "대선 이후 또는 연말 크리스마스 랠리 가능성 언급 보존"
        },
        {
            "id": "AS06",
            "name": "LTCM 및 2008 금융위기(서브프라임 90억 달러)",
            "condition": ("LTCM" in body_text or "롱텀" in body_text or "2008" in body_text or "서브프라임" in body_text or "금융위기" in body_text) and ("90억" in body_text or "레버리지" in body_text or "위기" in body_text or "역사" in body_text),
            "description": "LTCM 파산 및 2008년 금융위기(서브프라임 90억 달러 손실 등) 역사적 선례 보존"
        },
        {
            "id": "AS07",
            "name": "코어위브(CoreWeave) 매출/손실/부채 및 PSR 20~40배",
            "condition": ("코어위브" in body_text or "CoreWeave" in body_text) and ("25억" in body_text or "6억" in body_text or "100억" in body_text or "20" in body_text or "40" in body_text or "PSR" in body_text),
            "description": "코어위브 매출 25억, 손실 6억, 부채 100억, PSR 20~40배 과열 지표 보존"
        },
        {
            "id": "AS08",
            "name": "연준 개입 트리거(10~20% 불개입 vs 30% 폭락 개입)",
            "condition": ("연준" in body_text or "Fed" in body_text or "파월" in body_text) and ("개입" in body_text or "금리" in body_text or "30%" in body_text or "조정" in body_text or "트리거" in body_text),
            "description": "통상적 10~20% 조정 시 연준 불개입, 30% 이상 시스템 폭락 시 개입 트리거 보존"
        },
        {
            "id": "AS09",
            "name": "대선 전후 변동성 및 현금 비중 50% 전략",
            "condition": ("대선" in body_text or "11월 5일" in body_text or "현금" in body_text) and ("50%" in body_text or "비중" in body_text or "현금비중" in body_text or "전략" in body_text),
            "description": "미국 대선 전후 변동성 확대 및 현금 비중 50% 확보 전략 보존"
        }
    ]

    preserved_count = 0
    details = []
    for c in checks:
        matched = bool(c["condition"])
        if matched:
            preserved_count += 1
        details.append({
            "id": c["id"],
            "name": c["name"],
            "matched": matched,
            "description": c["description"]
        })

    words = re.findall(r'[가-힣a-zA-Z0-9]+', body_text)
    seen = set()
    dup_cnt = 0
    for i in range(len(words) - 2):
        g = (words[i], words[i+1], words[i+2])
        if g in seen: dup_cnt += 1
        else: seen.add(g)
    rep_rate = (dup_cnt / max(1, len(words))) * 100.0

    roleplay_terms = [kw for kw in ["최고 권위", "리서치 헤드", "당사 리서치", "본 보고서는", "투자권유", "안내드립니다"] if kw in body_text]

    return {
        "preserved_count": preserved_count,
        "total_checks": len(checks),
        "preservation_pct": (preserved_count / len(checks)) * 100.0,
        "repetition_rate": rep_rate,
        "roleplay_count": len(roleplay_terms),
        "details": details
    }

def execute_model(client: genai.Client, model_id: str, think_level: types.ThinkingLevel, transcript: str, price_key: str) -> Dict[str, Any]:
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
    
    prompt_tokens = getattr(usage, 'prompt_token_count', 0) or 0
    candidates_tokens = getattr(usage, 'candidates_token_count', 0) or 0
    thoughts_tokens = getattr(usage, 'thoughts_token_count', 0) or 0
    cached_tokens = getattr(usage, 'cached_content_token_count', 0) or 0
    total_tokens = getattr(usage, 'total_token_count', 0) or (prompt_tokens + candidates_tokens + thoughts_tokens)
    model_version = getattr(resp, 'model_version', model_id) or model_id
    finish_reason = resp.candidates[0].finish_reason if resp.candidates else "UNKNOWN"

    usd_cost, krw_cost, billable_out = calc_cost(price_key, prompt_tokens, candidates_tokens, thoughts_tokens)
    
    # 2027년 인상 후 비용 (3.8 Flash 전용)
    post2027_usd, post2027_krw, _ = calc_cost("gemini-3.8-flash-post2027", prompt_tokens, candidates_tokens, thoughts_tokens) if "3.8-flash" in model_id else (usd_cost, krw_cost, billable_out)

    monthly_capacity = int(10.0 / usd_cost) if usd_cost > 0 else 0
    post2027_capacity = int(10.0 / post2027_usd) if post2027_usd > 0 else 0

    return {
        "model_id": model_id,
        "thinking_level": str(think_level),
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
        "finish_reason": str(finish_reason),
        "cost": {
            "usd_per_video": usd_cost,
            "krw_per_video": krw_cost,
            "monthly_capacity_at_10usd": monthly_capacity,
            "post2027_usd": post2027_usd,
            "post2027_krw": post2027_krw,
            "post2027_monthly_capacity": post2027_capacity
        },
        "body_text": body_text
    }

def main():
    api_key = load_config()
    client = genai.Client(api_key=api_key)

    # 1. ID 861 자막 로드
    conn = sqlite3.connect('insights.db')
    c = conn.cursor()
    c.execute("SELECT id, video_id, title, channel_title, length(transcript), transcript FROM insights WHERE id = 861")
    row_861 = c.fetchone()
    conn.close()
    transcript_861 = row_861[5]

    with open('tests/results/id861_ground_truth.json', 'r', encoding='utf-8') as f:
        gt_list_861 = json.load(f)

    # 2. 알상무 자막 로드
    alsangmu_path = os.path.join('tests', 'transcripts', 'eWbLdwLtixU.txt')
    with open(alsangmu_path, 'r', encoding='utf-8') as f:
        transcript_alsangmu = f.read().strip()

    print("="*80)
    print("🚀 [종합 공정 비교 평가] A+ 2차 프롬프트 기반 모델별 단일 호출 실측")
    print("="*80)

    # =========================================================================
    # PART 1: ID 861 대상 E1 ~ E6 전체 실험 (단가 수정 및 thoughts_token_count 검증)
    # =========================================================================
    print("\n[PART 1] ID 861 반도체·메모리 영상 (자막 48,184자) E1~E6 전체 실측")
    
    models_to_test_861 = [
        ("E1", "gemini-3.1-flash-lite", types.ThinkingLevel.MINIMAL, "gemini-3.1-flash-lite"),
        ("E2", "gemini-3.1-flash-lite", types.ThinkingLevel.MEDIUM, "gemini-3.1-flash-lite"),
        ("E3", "gemini-3.5-flash-lite", types.ThinkingLevel.MEDIUM, "gemini-3.5-flash-lite"),
        ("E4", "gemini-3.8-flash", types.ThinkingLevel.MEDIUM, "gemini-3.8-flash"),
        ("E5", "gemini-3.1-flash-lite", types.ThinkingLevel.HIGH, "gemini-3.1-flash-lite"),
        ("E6", "gemini-3.8-flash", types.ThinkingLevel.LOW, "gemini-3.8-flash"),
    ]

    results_861 = {}
    for code, mid, t_lvl, pkey in models_to_test_861:
        print(f"\n▶ [{code}] {mid} (Thinking: {t_lvl}) 실행 중...")
        res = execute_model(client, mid, t_lvl, transcript_861, pkey)
        eval_res = evaluate_id861(res["body_text"], gt_list_861)
        res["evaluation"] = eval_res
        results_861[code] = res

        u = res["usage_metadata"]
        print(f"  ✅ 완료 | 소요: {res['elapsed_sec']:.2f}s | 토큰: In {u['prompt_token_count']:,}, Out {u['candidates_token_count']:,}, Think {u['thoughts_token_count']:,}, Total {u['total_token_count']:,}")
        print(f"  - 비용: 건당 ${res['cost']['usd_per_video']:.6f} ({res['cost']['krw_per_video']:.2f}원) | 월 $10 예산 처리량: {res['cost']['monthly_capacity_at_10usd']:,}편")
        if "3.8-flash" in mid:
            print(f"    * 2027년 인상 후 비용: 건당 ${res['cost']['post2027_usd']:.6f} ({res['cost']['post2027_krw']:.2f}원) | 월 처리량: {res['cost']['post2027_monthly_capacity']:,}편")
        print(f"  - 4대 주제 보존: {eval_res['theme_preservation_pct']:.1f}% ({eval_res['themes_preserved']}/{eval_res['themes_total']}) | 엄격 GT: {eval_res['strict_gt_pct']:.1f}% ({eval_res['strict_gt_count']}/10)")
        print(f"  - 본문 글자 수: {len(res['body_text']):,}자 | 중복률: {eval_res['repetition_rate']:.2f}% | 역할극/왜곡: {eval_res['roleplay_count']}/{eval_res['distortion_count']}건")

    out_file_861 = os.path.join('tests', 'results', f'comprehensive_e1_e6_id861_{time.strftime("%Y%m%d_%H%M%S")}.json')
    with open(out_file_861, 'w', encoding='utf-8') as f:
        json.dump(results_861, f, ensure_ascii=False, indent=2)
    print(f"\n💾 ID 861 전체 결과 JSON 저장 완료: {out_file_861}")

    # =========================================================================
    # PART 2: 알상무 영상(eWbLdwLtixU) 대상 E4 & E6 정밀 실측 검증
    # =========================================================================
    print("\n" + "="*80)
    print(f"[PART 2] 알상무 영상(eWbLdwLtixU) 자막 {len(transcript_alsangmu):,}자 대상 E4 및 E6 실측")
    print("="*80)

    models_to_test_alsangmu = [
        ("E4_ALSANGMU", "gemini-3.8-flash", types.ThinkingLevel.MEDIUM, "gemini-3.8-flash"),
        ("E6_ALSANGMU", "gemini-3.8-flash", types.ThinkingLevel.LOW, "gemini-3.8-flash"),
    ]

    results_alsangmu = {}
    for code, mid, t_lvl, pkey in models_to_test_alsangmu:
        print(f"\n▶ [{code}] {mid} (Thinking: {t_lvl}) 실행 중...")
        res = execute_model(client, mid, t_lvl, transcript_alsangmu, pkey)
        eval_res = evaluate_alsangmu(res["body_text"])
        res["evaluation"] = eval_res
        results_alsangmu[code] = res

        u = res["usage_metadata"]
        print(f"  ✅ 완료 | 소요: {res['elapsed_sec']:.2f}s | 토큰: In {u['prompt_token_count']:,}, Out {u['candidates_token_count']:,}, Think {u['thoughts_token_count']:,}, Total {u['total_token_count']:,}")
        print(f"  - 비용: 건당 ${res['cost']['usd_per_video']:.6f} ({res['cost']['krw_per_video']:.2f}원) | 월 $10 예산 처리량: {res['cost']['monthly_capacity_at_10usd']:,}편")
        print(f"    * 2027년 인상 후 비용: 건당 ${res['cost']['post2027_usd']:.6f} ({res['cost']['post2027_krw']:.2f}원) | 월 처리량: {res['cost']['post2027_monthly_capacity']:,}편")
        print(f"  - 9대 핵심 검증 항목 보존율: {eval_res['preservation_pct']:.1f}% ({eval_res['preserved_count']}/{eval_res['total_checks']})")
        print(f"  - 본문 글자 수: {len(res['body_text']):,}자 | 중복률: {eval_res['repetition_rate']:.2f}% | 역할극: {eval_res['roleplay_count']}건")
        
        # 상세 항목 매칭 상태 출력
        for d in eval_res["details"]:
            status = "⭕ 보존" if d["matched"] else "❌ 누락"
            print(f"    * [{d['id']}] {d['name']}: {status}")

        # 생성 전문 저장
        txt_out = os.path.join('tests', 'results', f'{code}_generated_report.md')
        with open(txt_out, 'w', encoding='utf-8') as f:
            f.write(res["body_text"])
        print(f"  💾 생성 결과 전문 저장: {txt_out}")

    out_file_alsangmu = os.path.join('tests', 'results', f'comprehensive_alsangmu_{time.strftime("%Y%m%d_%H%M%S")}.json')
    with open(out_file_alsangmu, 'w', encoding='utf-8') as f:
        json.dump(results_alsangmu, f, ensure_ascii=False, indent=2)
    print(f"\n💾 알상무 영상 전체 결과 JSON 저장 완료: {out_file_alsangmu}")

if __name__ == "__main__":
    main()
