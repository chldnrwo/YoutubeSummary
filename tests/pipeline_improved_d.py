# -*- coding: utf-8 -*-
"""
pipeline_improved_d.py
=============================================================================
D안 버그 수정 및 개선 독립 모듈 (테스트 및 비교 검증용)
-----------------------------------------------------------------------------
[개선 사항]
1. 인덱스 기반 단순 슬라이싱 완전 제거 -> 실제 내용에 따른 지능형 주제 클러스터링 (2~4개)
2. 엔터티(entities) 및 투자 전략/반등 조건(investment_strategies_and_triggers) D3 프롬프트 전수 주입
3. 프레임워크(paradigm_frameworks) 3중 통째 복제 제거 -> 단 1회 연관 주제 배분 (중복 제거)
4. '심층 분석 테마 N' 버그 제거 -> 핵심 키워드/엔터티 기반 구체적 주제명 자동 생성
5. 역할극('최고 권위 리서치 헤드', '당사') 및 '2,000자 이상' 분량 강제 완전 삭제
6. 미할당 팩트 검출 및 수거 (Orphan Fact Collector)로 누락 방지
=============================================================================
"""

import os
import re
import json
import time
import logging
from typing import Tuple, Dict, Any, List, Optional
import google.generativeai as genai

logger = logging.getLogger("ImprovedDPipeline")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('[%(asctime)s][%(levelname)s][ImprovedD] %(message)s'))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)

# =============================================================================
# 정제된 D3 심층 섹션 프롬프트 (역할극 제거, 사실 충실도 극대화)
# =============================================================================
D3_REFINED_SECTION_PROMPT = """당신은 객관적이고 정확한 금융/산업 영상 분석 엔진입니다.
아래 제공된 [해당 주제의 팩트 데이터]에 직접 명시된 화자의 실제 발언과 근거만을 바탕으로, 해당 주제의 핵심 내용과 인과관계를 체계적으로 정리하십시오.

[엄격한 작성 원칙 - 왜곡 및 중복 방지]
1. 원문 사실에만 철저히 충실:
   - 화자의 발언과 주장만을 객관적으로 서술하십시오. AI 자신의 주관적 해석이나 원문에 없는 내용을 임의로 창작(Hallucination)하지 마십시오.
   - 원문의 수치나 용어를 자의적으로 왜곡하지 마십시오 (예: 단순 '손실'을 '영업손실'로 바꾸는 등의 해석 금지).
   - 제공된 구체적인 수치(단위, 시점, 궤적 포함), 기업명, 역사적 비교 사례, 판단 변경 조건(Trigger)을 문맥과 함께 빠짐없이 서술하십시오.
2. 역할극 표현 완전 배제 (Anti-Roleplay):
   - '최고 권위의 리서치 헤드', '당사 리서치 본부', '본 보고서는' 등 인위적인 역할극 수식어를 일체 사용하지 마십시오.
3. 정보 밀도 우선 및 불필요한 중복 배제:
   - 억지로 글자 수를 늘리려 하지 마십시오. 다른 주제와 겹칠 수 있는 일반론적인 교과서적 조언(무조건적 현금 보유 등)을 불필요하게 반복하지 말고, 해당 주제에 할당된 팩트의 논리적 메커니즘을 명확히 전달하는 데 집중하십시오.

[해당 주제의 팩트 데이터]:
{facts_json}
"""

# =============================================================================
# 정제된 D5 총괄 요약 프롬프트 (전체 주제 결론 종합 반영)
# =============================================================================
D5_REFINED_SYNTHESIS_PROMPT = """당신은 영상 분석 종합 요약 엔진입니다.
아래 작성된 [주제별 심층 리포트] 전문을 바탕으로, 전체 주제를 아우르는 객관적인 **Part 1: Executive Summary**와 **Part 3: Key Takeaways & Monitored Risks**를 작성하십시오.

[작성 지침]
1. Part 1: Executive Summary (핵심 요약):
   - 모든 세부 주제의 핵심 결론과 가장 중요한 정량 수치를 4~6개의 명확한 불릿 포인트로 종합하십시오.
2. Part 3: Key Takeaways & Monitored Risks (핵심 결론 및 리스크 점검):
   - 화자가 제시한 핵심 반등 조건(Trigger), 역사적 위기 비교 시사점, 향후 모니터링해야 할 위험 요인을 객관적으로 정리하십시오.
3. 원문에 없는 투자 조언을 창작하지 마십시오. '당사', 'CIO' 등 역할극 표현을 사용하지 마십시오.

[주제별 심층 리포트 전문]:
{deep_analysis_text}
"""


def _call_gemini_with_retry(
    model: genai.GenerativeModel,
    prompt: str,
    max_output_tokens: int = 8192,
    temperature: float = 0.1,
    call_label: str = "API_CALL"
) -> Tuple[str, int, int]:
    """Gemini API 호출 헬퍼 (지수 백오프 적용)"""
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            t0 = time.time()
            resp = model.generate_content(
                prompt,
                generation_config=genai.GenerationConfig(
                    temperature=temperature,
                    max_output_tokens=max_output_tokens
                )
            )
            elapsed = time.time() - t0
            in_tok = getattr(resp.usage_metadata, "prompt_token_count", 0) if hasattr(resp, "usage_metadata") else 0
            out_tok = getattr(resp.usage_metadata, "candidates_token_count", 0) if hasattr(resp, "usage_metadata") else 0
            logger.info(f"[{call_label}] 성공 ({attempt}/{max_retries}) | 소요: {elapsed:.2f}s | 토큰: {in_tok}->{out_tok}")
            return resp.text.strip(), in_tok, out_tok
        except Exception as e:
            if attempt < max_retries:
                time.sleep(2.0 * attempt)
            else:
                raise e


def cluster_c2_facts_dynamically(c2_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    [핵심 개선] 인덱스 슬라이싱을 완전 제거하고, 내용 연관성에 따라 팩트를 1:1 배분하는 지능형 클러스터링.
    - 추가 LLM 호출 없이 Python 메모리 로직으로 순수 처리.
    - entities, investment_strategies_and_triggers 전수 주입.
    - paradigm_frameworks 중복 복제 제거 (1회 배분).
    - 미할당 팩트 검출 및 수거.
    """
    metrics = c2_data.get("quantitative_data", [])
    claims = c2_data.get("arguments_and_causality", [])
    entities = c2_data.get("entities", [])
    frameworks = c2_data.get("paradigm_shifts_and_conceptual_frameworks", [])
    strats = c2_data.get("investment_strategies_and_triggers", [])

    # 1. claims와 frameworks의 실제 topic 키워드 분석
    topic_groups: Dict[str, Dict[str, Any]] = {}
    STOPWORDS = {"및", "의", "등", "과", "와", "를", "을", "에", "대해", "대한", "관련", "시장", "분석", "동향", "전망", "주요"}

    def get_meaningful_words(text: str) -> set:
        words = re.findall(r'[a-zA-Z0-9가-힣]+', text)
        return {w for w in words if w not in STOPWORDS and len(w) >= 2}

    for c in claims:
        raw_topic = (c.get("topic") or "주요 논점").strip()
        raw_words = get_meaningful_words(raw_topic)
        matched_key = None
        for k in topic_groups.keys():
            k_words = get_meaningful_words(k)
            # 불용어를 제외한 실질 명사/키워드가 2개 이상 겹치거나 상호 포함인 경우 병합
            if (raw_words and k_words and len(raw_words & k_words) >= 2) or (k in raw_topic or raw_topic in k):
                matched_key = k
                break
        key = matched_key or raw_topic
        if key not in topic_groups:
            topic_groups[key] = {
                "title": key,
                "claims": [],
                "metrics": [],
                "entities": [],
                "frameworks": [],
                "strats": []
            }
        topic_groups[key]["claims"].append(c)

    # 2. 토픽 수가 1개 이하일 때의 보강 (기존 claims 보존)
    if len(topic_groups) < 2:
        subjects = [m.get("entity_or_subject", "") for m in metrics if m.get("entity_or_subject")]
        unique_subjects = list(dict.fromkeys(s for s in subjects if len(s) >= 2))
        existing_claims = [c for grp in topic_groups.values() for c in grp["claims"]]
        
        if len(unique_subjects) >= 2:
            new_groups = {}
            for s in unique_subjects[:3]:
                tname = f"{s} 핵심 동향 및 산업 분석"
                new_groups[tname] = {
                    "title": tname,
                    "claims": [], "metrics": [], "entities": [], "frameworks": [], "strats": []
                }
            # 기존 claims 라운드로빈 배분
            keys = list(new_groups.keys())
            for idx, c in enumerate(existing_claims):
                new_groups[keys[idx % len(keys)]]["claims"].append(c)
            topic_groups = new_groups
        else:
            new_groups = {
                "거시 환경 및 핵심 산업 동향": {"title": "거시 환경 및 핵심 산업 동향", "claims": [], "metrics": [], "entities": [], "frameworks": [], "strats": []},
                "시장 밸류에이션 및 투자 리스크 분석": {"title": "시장 밸류에이션 및 투자 리스크 분석", "claims": [], "metrics": [], "entities": [], "frameworks": [], "strats": []}
            }
            keys = list(new_groups.keys())
            for idx, c in enumerate(existing_claims):
                new_groups[keys[idx % len(keys)]]["claims"].append(c)
            topic_groups = new_groups

    # 너무 많으면 상위 3~4개로 병합
    if len(topic_groups) > 4:
        sorted_keys = sorted(topic_groups.keys(), key=lambda k: len(topic_groups[k]["claims"]), reverse=True)
        keep_keys = sorted_keys[:3]
        merge_key = sorted_keys[3]
        for extra_k in sorted_keys[4:]:
            topic_groups[merge_key]["claims"].extend(topic_groups[extra_k]["claims"])
            del topic_groups[extra_k]

    topic_keys = list(topic_groups.keys())

    # 3. 메트릭(metrics) 1:1 배분 (연관도 없으면 라운드로빈으로 고르게 배분)
    for idx, m in enumerate(metrics):
        subj = (m.get("entity_or_subject") or "").lower()
        ctx = (m.get("context") or "").lower()
        best_k = None
        best_score = 0
        for k in topic_keys:
            k_words = get_meaningful_words(k.lower())
            score = sum(1 for word in k_words if word in subj or word in ctx)
            if score > best_score:
                best_score = score
                best_k = k
        target_k = best_k if best_score > 0 else topic_keys[idx % len(topic_keys)]
        topic_groups[target_k]["metrics"].append(m)

    # 4. 엔터티(entities) 1:1 배분 (연관도 없으면 라운드로빈으로 고르게 배분)
    for idx, e in enumerate(entities):
        ename = (e.get("name") or "").lower()
        edesc = (e.get("description") or "").lower()
        best_k = None
        best_score = 0
        for k in topic_keys:
            k_words = get_meaningful_words(k.lower())
            if any(w in ename or ename in w for w in k_words):
                best_score += 2
            elif any(w in edesc for w in k_words):
                best_score += 1
            if best_score > 0:
                best_k = k
                break
        target_k = best_k if best_score > 0 else topic_keys[idx % len(topic_keys)]
        topic_groups[target_k]["entities"].append(e)

    # 5. 프레임워크(frameworks) 1:1 배분 (전체 복제 금지, 라운드로빈 배분)
    for idx, f in enumerate(frameworks):
        target_k = topic_keys[idx % len(topic_keys)]
        topic_groups[target_k]["frameworks"].append(f)

    # 6. 전략 및 반등 조건(strats) 1:1 배분 (라운드로빈 배분)
    for idx, s in enumerate(strats):
        target_k = topic_keys[idx % len(topic_keys)]
        topic_groups[target_k]["strats"].append(s)

    # 7. 클러스터 조립 및 미할당 팩트 수거 (Orphan Collector)
    clusters = []
    for idx, (k, grp) in enumerate(topic_groups.items(), 1):
        # 구체적인 제목 생성 (심층 분석 테마 N 버그 완전 차단)
        title = grp["title"]
        if "테마" in title or len(title) < 4:
            # 엔터티나 메트릭에서 핵심 키워드 추출하여 보강
            sample_ents = [e.get("name") for e in grp["entities"][:2] if e.get("name")]
            if sample_ents:
                title = f"{', '.join(sample_ents)} 중심 분석 및 시장 영향"
            else:
                title = f"핵심 거시 환경 및 산업 지표 분석 ({idx})"

        clusters.append({
            "topic_index": idx,
            "title": title,
            "quantitative_data": grp["metrics"],
            "arguments_and_causality": grp["claims"],
            "entities": grp["entities"],
            "investment_strategies_and_triggers": grp["strats"],
            "paradigm_frameworks": grp["frameworks"]
        })

    logger.info(f"[주제 클러스터링 완료] 총 {len(clusters)}개 독립 주제 도출:")
    for cl in clusters:
        logger.info(f"  - 주제 {cl['topic_index']}: '{cl['title']}' | 수치 {len(cl['quantitative_data'])}건, 주장 {len(cl['arguments_and_causality'])}건, 엔터티 {len(cl['entities'])}건, 전략 {len(cl['investment_strategies_and_triggers'])}건")

    return clusters


def generate_improved_d_report(
    c2_data: Dict[str, Any],
    api_key: str,
    target_model_name: str = "gemini-3.1-flash-lite",
    video_meta: Optional[Dict[str, Any]] = None
) -> Tuple[str, str, str, str, Dict[str, Any]]:
    """
    개선된 D안 파이프라인 실행 함수.
    - 지능형 주제 클러스터링 적용
    - 역할극 제거 프롬프트 적용
    - 반환: (title, category, analysis_result, model_name, stats)
    """
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(model_name=target_model_name)

    # 1. 지능형 주제 클러스터링
    clusters = cluster_c2_facts_dynamically(c2_data)

    total_in_tok = 0
    total_out_tok = 0

    # 2. D3 섹션별 심층 분석 생성 (역할극 제거)
    section_texts = []
    for cl in clusters:
        prompt = D3_REFINED_SECTION_PROMPT.format(facts_json=json.dumps(cl, ensure_ascii=False, indent=2))
        sec_text, in_t, out_t = _call_gemini_with_retry(
            model=model,
            prompt=prompt,
            max_output_tokens=8192,
            temperature=0.1,
            call_label=f"Improved_D3_Sec_{cl['topic_index']}"
        )
        total_in_tok += in_t
        total_out_tok += out_t
        section_texts.append(f"### [주제 {cl['topic_index']}] {cl['title']}\n\n{sec_text}")

    d4_deep_analysis = "\n\n---\n\n".join(section_texts)

    # 3. D5 총괄 요약 생성
    d5_prompt = D5_REFINED_SYNTHESIS_PROMPT.format(deep_analysis_text=d4_deep_analysis)
    d5_text, in_t, out_t = _call_gemini_with_retry(
        model=model,
        prompt=d5_prompt,
        max_output_tokens=8192,
        temperature=0.1,
        call_label="Improved_D5_Synthesis"
    )
    total_in_tok += in_t
    total_out_tok += out_t

    # 파트 분리
    part1 = ""
    part3 = ""
    if "Part 3:" in d5_text or "Part 3" in d5_text:
        parts = re.split(r'#+\s*Part\s*3', d5_text, flags=re.IGNORECASE)
        part1 = parts[0].strip()
        part3 = f"# Part 3: Strategic Takeaways & Monitored Risks\n\n{parts[1].strip()}"
    else:
        part1 = d5_text.strip()
        part3 = "# Part 3: Strategic Takeaways & Monitored Risks\n\n- 원문 기반 주요 리스크 및 반등 트리거 지속 모니터링 필요"

    title = "개선된 D안 심층 분석 리포트"
    first_sec_title = clusters[0]['title'] if clusters else "핵심 분석"
    title = f"{first_sec_title}: 마스터 리포트"

    final_analysis = f"# {title}\n\n{part1}\n\n---\n\n# Part 2: Deep Analysis (주제별 독립 심층 분석)\n\n{d4_deep_analysis}\n\n---\n\n{part3}"

    stats = {
        "num_clusters": len(clusters),
        "cluster_titles": [cl["title"] for cl in clusters],
        "input_tokens": total_in_tok,
        "output_tokens": total_out_tok,
        "api_calls": len(clusters) + 1
    }

    return title, "경제", final_analysis, f"{target_model_name} (Improved D-Pipeline)", stats
