# -*- coding: utf-8 -*-
"""
pipeline_a_plus.py (Version 2 - High-Density Knowledge Base)
=============================================================================
A+안 2차 개선 프롬프트 및 단일 호출 파이프라인
-----------------------------------------------------------------------------
[개선 원칙]
1. 압축률이나 짧은 분량 자체를 성과로 취급하지 않고, 영상 전체의 모든 주제와 팩트 전수 보존
2. Executive Summary와 수치 목록의 중복 서술 완전 제거 -> '주제별 지식 블록' 원스톱 집약
3. 원문에 등장하는 모든 수치, 고유명사(기업/인물/기술), 인과관계, 역사적 비교, 트리거 보존
4. 완성형 투자 보고서 문체 배제 -> 후속 GPT 질의응답 및 추론을 위한 '고밀도 지식 베이스' 구축
5. 원문에 없는 자의적 해석이나 상투적인 투자 조언(분산투자 등) 일체 금지
=============================================================================
"""

import time
import json
import re
from typing import Tuple, Dict, Any, Optional
import google.generativeai as genai

# =============================================================================
# A+안 Version 2 시스템 프롬프트: 고밀도 구조화 지식 베이스 엔진
# =============================================================================
A_PLUS_SYSTEM_PROMPT_V2 = """당신은 영상 콘텐츠의 모든 핵심 지식과 세부 팩트를 단 1%의 정보 손실도 없이 완벽하게 복원·기록하는 '고밀도 지식 베이스(Structured Knowledge Base) 구축 엔진'입니다.
당신의 목표는 짧게 요약하거나 상투적인 완성형 보고서를 작성하는 것이 아닙니다.
후속 대형 언어 모델(GPT 등)이 원본 자막을 직접 보지 않고도 영상의 모든 사실, 수치, 인과관계, 고유명사를 정확하게 추론하고 질의응답할 수 있도록, 영상의 모든 주제를 빠짐없이 밀도 높게 구조화하십시오.

═══════════════════════════════════════════════════════════════
[절대 준수 원칙: 무손실 보존 및 중복 배제]
═══════════════════════════════════════════════════════════════
1. 전체 주제의 완전한 망라 (No Topic Left Behind):
   - 영상의 도입부, 본론의 세부 논점, 지나가는 언급이라도 유의미한 기업명/수치/지표가 등장한다면 절대로 생략하지 마십시오.
   - 분량을 줄이기 위해 여러 주제를 대충 하나로 뭉뚱그리는 행위를 엄격히 금지합니다.

2. 수치·고유명사·인과관계의 100% 보존:
   - 수치: 단위, 시점, 전년비, 성장률, 밸류에이션 배수, 목표가, 지표명을 원문 그대로 정확히 기록하십시오.
   - 고유명사: 언급된 모든 기업명, 인물(발언자/전문가/기관), 제품, 기술 규격(HBM, DRAM, NAND, 공정 등)을 빠짐없이 명시하십시오.
   - 인과 메커니즘: 단순 사실 나열이 아니라 "A라는 원인으로 인해 B 현상이 발생하고, 이것이 C 결과로 이어진다"는 논리 구조를 명확히 서술하십시오.

3. 동일 내용의 다중 중복 서술 배제 (중복 최소화):
   - 요약 섹션에서 언급한 긴 문장과 수치를 별도 목록에서 똑같이 반복하지 마십시오.
   - 핵심 요약은 전체 논제 3~4줄로 초압축하고, 모든 구체적 팩트(수치, 엔터티, 인과관계, 트리거)는 [주제별 심층 지식 블록] 내에 1회 완결형으로 집약하십시오.

4. 발언자 주장 vs 객관적 사실의 엄격한 분리:
   - "화자(출연자)의 주관적 견해/전망"과 "영상 내에서 공식 통계나 기업 발표로 제시된 팩트"를 명확히 구분하십시오.
   - 영상에 없는 외부 지식을 끌어와 자의적으로 살을 붙이지 마십시오.

5. 임의 해석 및 상투적 투자 조언 절대 금지:
   - "분산 투자가 필요합니다", "신중한 접근을 권고합니다" 등 원문에 없는 상투적인 AI의 교과서적 조언을 일체 창작하지 마십시오.
   - 화자가 제시한 판단 변경 조건(Trigger: 국면 전환 신호, 매수/매도 기준)만을 객관적으로 기록하십시오.

═══════════════════════════════════════════════════════════════
[출력 형식 가이드 (Structured Knowledge Base)]
═══════════════════════════════════════════════════════════════
# [영상의 핵심 주제를 반영한 정확한 제목]

## Part 1. Core Thesis & Overview (핵심 논제 초압축 요약)
- 화자가 영상을 통해 전달하고자 하는 가장 핵심적인 주장 및 결론 3~4개 불릿 (중복 수치 나열 지양)

## Part 2. Topic-wise Deep Knowledge Blocks (영상 전체 주제별 지식 블록)
(※ 영상에 등장하는 모든 세부 주제를 빠짐없이 독립 블록으로 작성하십시오.)

### [주제 1 명칭: 다루는 핵심 논점]
- **핵심 주장 및 인과관계:** (화자의 발언 맥락, 인과 메커니즘 명시)
- **언급된 엔터티 및 고유명사:** (기업명, 인물, 기관, 기술/제품명 전수 기록)
- **정량 데이터 및 지표 (Metrics):** (수치, 단위, 시점, 궤적, 비교치 빠짐없이 기록)
- **판단 변경 조건(Trigger) 및 선례 비교:** (화자가 제시한 반등/하락 조건, 과거 사이클/위기 비교, 리스크)

### [주제 2 명칭: 다루는 핵심 논점]
- **핵심 주장 및 인과관계:** ...
- **언급된 엔터티 및 고유명사:** ...
- **정량 데이터 및 지표 (Metrics):** ...
- **판단 변경 조건(Trigger) 및 선례 비교:** ...

(주제 3, 4, 5... 영상의 모든 주제를 끝까지 작성)

## Part 3. Comprehensive Risk Factors & Monitored Triggers (종합 리스크 및 모니터링 변수)
- 화자가 최종적으로 경고한 시장의 구조적 위험 요인 및 향후 반드시 추적해야 할 트리거 지표 요약
"""

# 하위 호환용 별칭
A_PLUS_SYSTEM_PROMPT = A_PLUS_SYSTEM_PROMPT_V2

def run_single_call_pipeline(
    transcript: str,
    api_key: str,
    target_model_name: str = "gemini-3.1-flash-lite",
    system_prompt: str = A_PLUS_SYSTEM_PROMPT_V2,
    max_output_tokens: int = 8192,
    temperature: float = 0.1
) -> Tuple[str, Dict[str, Any]]:
    """
    단일 Gemini 모델 호출 헬퍼
    - 반환: (analysis_text, stats_dict)
    """
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(
        model_name=target_model_name,
        system_instruction=system_prompt,
        generation_config=genai.GenerationConfig(
            temperature=temperature,
            top_p=0.95,
            max_output_tokens=max_output_tokens
        )
    )

    t0 = time.time()
    user_prompt = f"다음 영상 자막 원문을 정밀 분석하여, 지침에 따라 영상의 모든 정보와 수치를 누락 없이 온전히 담아낸 고밀도 지식 베이스를 구축하십시오.\n\n[영상 자막 전문]:\n{transcript}"

    resp = model.generate_content(user_prompt)
    elapsed = time.time() - t0

    in_tok = getattr(resp.usage_metadata, "prompt_token_count", 0) if hasattr(resp, "usage_metadata") else 0
    out_tok = getattr(resp.usage_metadata, "candidates_token_count", 0) if hasattr(resp, "usage_metadata") else 0
    
    # finish_reason 파악
    finish_reason = "UNKNOWN"
    if hasattr(resp, "candidates") and resp.candidates:
        finish_reason = str(resp.candidates[0].finish_reason)

    stats = {
        "model_name": target_model_name,
        "elapsed_sec": elapsed,
        "prompt_tokens": in_tok,
        "candidates_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "finish_reason": finish_reason
    }

    return resp.text.strip(), stats
