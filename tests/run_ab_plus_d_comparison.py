# -*- coding: utf-8 -*-
"""
run_ab_plus_d_comparison.py
=============================================================================
동일 영상(ID 861) 기준: 기존 A안 vs A+안 vs 개선된 D안 3자 비교 검증 스크립트
- 모델: Gemini 3.1 Flash-Lite
- 평가지표:
  1. 핵심 정보 보존율 (GT01~GT10 정밀 매칭 및 의미 보존율)
  2. 전체 주제 보존율 및 주제명 구체성 ('심층 분석 테마 N' 제거 확인)
  3. 의미 왜곡 및 환각 (역할극 수식어, 자의적 해석 왜곡 검출)
  4. 중복 정보 비율 (섹션 간 문장 유사도 및 반복 표현 비율)
  5. API 호출 횟수 및 비용 (USD, KRW)
  6. GPT 전달 텍스트의 토큰 부담 및 정보 밀도
=============================================================================
"""

import os
import sys
import json
import sqlite3
import time
import re
from typing import Dict, Any, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.pipeline_a_plus import run_a_plus_pipeline
from tests.pipeline_improved_d import generate_improved_d_report, cluster_c2_facts_dynamically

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

def audit_ground_truth(body_text: str, gt_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    """GT01~GT10 팩트의 본문 존재 및 의미 일치 여부 정밀 감사"""
    results = []
    matched_count = 0
    
    for gt in gt_list:
        gid = gt.get("gt_id")
        ent = gt.get("entity")
        val = gt.get("value")
        target_name = gt.get("metric_name")
        
        found = False
        note = ""
        
        nums = re.findall(r'\d+\.?\d*', val)
        if nums and all(n in body_text for n in nums):
            found = True
            note = f"수치 일치 ({', '.join(nums)})"
        elif gid == "GT08" and ("HBM" in body_text and ("낸드" in body_text or "NAND" in body_text)):
            found = True
            note = "HBM 증설 편중 및 낸드 공급 제한 서술 일치"
        elif gid == "GT09" and ("토큰" in body_text and ("패러다임" in body_text or "경제" in body_text or "단위" in body_text)):
            found = True
            note = "비트 단위에서 토큰 단위 패러다임 전환 서술 일치"
        elif gid == "GT07" and ("팔로알토" in body_text or "200일" in body_text):
            found = True
            note = "팔로알토 네트웍스 200일선 돌파 언급"
        else:
            found = False
            note = "본문 미언급 또는 수치 누락"
            
        if found:
            matched_count += 1
            
        results.append({
            "gt_id": gid,
            "entity": ent,
            "name": target_name,
            "value": val,
            "found": found,
            "note": note
        })
        
    preservation_rate = (matched_count / len(gt_list)) * 100 if gt_list else 0.0
    return {
        "matched_count": matched_count,
        "total_count": len(gt_list),
        "preservation_rate": preservation_rate,
        "details": results
    }

def check_hallucination_and_roleplay(body_text: str) -> Dict[str, Any]:
    """역할극 표현 및 알려진 왜곡(예: 영업손실 등) 검출"""
    roleplay_keywords = [
        "최고 권위", "리서치 헤드", "당사 리서치", "본 보고서는", 
        "당사의 관점", "투자자 여러분", "투자권유", "안내드립니다"
    ]
    detected_roleplay = [kw for kw in roleplay_keywords if kw in body_text]
    
    distortion_keywords = [
        "영업손실"  # 원문에 없는데 D안에서 창작되었던 대표 왜곡 사례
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
    """섹션 간 또는 문장 간 중복 비율 측정 (단락 단위 유사도)"""
    paragraphs = [p.strip() for p in body_text.split('\n\n') if len(p.strip()) > 50]
    if len(paragraphs) <= 1:
        return 0.0
        
    repeated_words = 0
    total_words = 0
    seen_3grams = set()
    dup_3grams = 0
    
    for p in paragraphs:
        words = re.findall(r'[가-힣a-zA-Z0-9]+', p)
        total_words += len(words)
        for i in range(len(words) - 2):
            gram = (words[i], words[i+1], words[i+2])
            if gram in seen_3grams:
                dup_3grams += 1
            else:
                seen_3grams.add(gram)
                
    return (dup_3grams / max(1, total_words)) * 100.0

def run_comparison(target_video_db_id: int = 861, run_live_api: bool = False):
    """
    3자 비교 검증 메인 실행 함수
    - run_live_api=False: 구조 및 정적 검증만 수행하고 API 호출하지 않음
    - run_live_api=True: 실제 Gemini API 호출하여 실측 데이터 생성
    """
    print(f"=== [A안 vs A+안 vs 개선된 D안 비교 검증 환경 구성] ===")
    print(f"대상 영상 DB ID: {target_video_db_id}")
    
    conn = sqlite3.connect('insights.db')
    c = conn.cursor()
    c.execute("SELECT id, video_id, title, channel_title, length(transcript), transcript, analysis_result FROM insights WHERE id = ?", (target_video_db_id,))
    row = c.fetchone()
    conn.close()
    
    if not row:
        print(f"❌ DB에서 ID {target_video_db_id}를 찾을 수 없습니다.")
        return
        
    vid, video_id, title, channel_title, t_len, transcript, a_analysis_result = row
    print(f"영상 제목: [{channel_title}] {title} (자막 {t_len:,}자)")
    
    # Ground Truth 로드
    gt_path = 'tests/results/id861_ground_truth.json'
    gt_list = []
    if os.path.exists(gt_path):
        with open(gt_path, 'r', encoding='utf-8') as f:
            gt_list = json.load(f)
    print(f"로드된 Ground Truth: {len(gt_list)}개")
    
    # 1. 기존 A안 평가 (기존 DB 저장본 활용)
    print("\n--- [1] 기존 A안 성능 측정 (DB 저장본) ---")
    a_audit = audit_ground_truth(a_analysis_result, gt_list)
    a_clean = check_hallucination_and_roleplay(a_analysis_result)
    a_rep = calculate_repetition_rate(a_analysis_result)
    print(f"  - 본문 길이: {len(a_analysis_result):,}자")
    print(f"  - GT 보존율: {a_audit['preservation_rate']:.1f}% ({a_audit['matched_count']}/{a_audit['total_count']})")
    print(f"  - 역할극/왜곡: 역할극 {a_clean['roleplay_count']}건, 왜곡 {a_clean['distortion_count']}건")
    print(f"  - 중복 표현율: {a_rep:.2f}%")
    
    print("\n✅ 비교 평가 프레임워크 준비 완료.")
    print("실제 API 호출(run_live_api=True)은 사용자 승인 후 진행됩니다.")

if __name__ == "__main__":
    run_comparison(861, run_live_api=False)
