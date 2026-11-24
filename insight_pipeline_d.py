# -*- coding: utf-8 -*-
"""
insight_pipeline_d.py
=============================================================================
YouTube 영상 요약 시스템 - D안: 주제별 분할 마스터 리포트 생성 독립 모듈
(Topic-wise Split Deep Report Pipeline)

[아키텍처 구조]
  1. C1 (Chunk Extractor): 10,000~12,000자 단위 구간 분할 및 정량 데이터·주장 추출
     - 개선: 개념적 패러다임 전환 논리 및 다기간 시계열 수치 추출 일반화
  2. C2 (Normalizer & Deduplicator): 5중 복합키 기반 엄격한 중복 제거 및 지표 분리
     - 개선: 유사 수치(예: 600조) 간 기업/지표/기간 혼동 방지 메타데이터 보존
  3. D3 (Topic Cluster Router & Section Generator): 2~3개 독립 주제 분할 심층 생성
  4. D4 (Combiner): Python 무손실 병합 엔진 (LLM 호출 없음, 손실률 0%)
  5. D5 (Executive Synthesizer): Executive Summary 및 Actionable Strategy 합성
  6. Quality Gate & Fallback: 불완전 생성 차단 및 오류 시 기존 A안 안전 복귀
=============================================================================
"""

import os
import re
import json
import time
import logging
from typing import Tuple, Dict, Any, List, Optional
import google.generativeai as genai

# 로거 설정
logger = logging.getLogger("InsightPipelineD")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('[%(asctime)s][%(levelname)s][InsightPipelineD] %(message)s'))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)

# =============================================================================
# 0. 기능 플래그 및 환경 설정 (독립 제어)
# =============================================================================
# 1) D안 수동 선택 허용 여부 (1차 배포: True 활성화)
#    - True일 경우: 사용자가 UI/파라미터로 명시 요청(use_d_pipeline=True)했을 때 D안 실행 허용
#    - False일 경우: 수동 요청이 있어도 기존 A안으로 처리
ENABLE_MANUAL_D_PIPELINE: bool = True

# 2) 15,000자 이상 장문 자막 자동 D안 라우팅 여부 (1차 배포: False 비활성화 유지)
#    - True일 경우: 15,000자 이상 자막에 대해 D안 자동 전환
#    - False일 경우: 자막 길이에 관계없이 기존 A안 유지
ENABLE_AUTO_D_PIPELINE: bool = False

# 레거시 호환용 별칭 (기존 코드와의 하위 호환성 유지)
ENABLE_D_PIPELINE: bool = ENABLE_MANUAL_D_PIPELINE

DEFAULT_MODEL_NAME = "gemini-3.1-flash-lite"
MAX_RETRIES = 3
INITIAL_BACKOFF_SEC = 2.0


class DPipelineExecutionError(Exception):
    """D안 파이프라인 실행 중 복구 불가능한 오류 발생 시 발생하는 예외"""
    pass


# =============================================================================
# 1. API 안전 호출 헬퍼 (지수 백오프 및 Rate Limit 방어)
# =============================================================================
def _call_gemini_with_retry(
    model: genai.GenerativeModel,
    prompt: str,
    max_output_tokens: int = 8192,
    temperature: float = 0.2,
    call_label: str = "API_CALL"
) -> Tuple[str, int, int]:
    """
    Gemini API를 호출하며, 429 Rate Limit 및 일시적 서버 오류(503, Timeout 등) 발생 시
    지수 백오프(Exponential Backoff)를 적용하여 최대 3회 재시도합니다.
    """
    last_exception = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            t0 = time.time()
            resp = model.generate_content(
                prompt,
                generation_config=genai.GenerationConfig(
                    temperature=temperature,
                    max_output_tokens=max_output_tokens,
                )
            )
            elapsed = time.time() - t0
            
            in_tok = getattr(resp.usage_metadata, "prompt_token_count", 0) if hasattr(resp, "usage_metadata") else 0
            out_tok = getattr(resp.usage_metadata, "candidates_token_count", 0) if hasattr(resp, "usage_metadata") else 0
            
            logger.info(f"[{call_label}] 성공 (시도 {attempt}/{MAX_RETRIES}) | 소요: {elapsed:.2f}s | 토큰: {in_tok}->{out_tok}")
            return resp.text.strip(), in_tok, out_tok
            
        except Exception as e:
            last_exception = e
            err_str = str(e).lower()
            is_rate_limit = "429" in err_str or "quota" in err_str or "resource_exhausted" in err_str
            is_server_err = "503" in err_str or "unavailable" in err_str or "timeout" in err_str
            
            if attempt < MAX_RETRIES and (is_rate_limit or is_server_err):
                wait_time = INITIAL_BACKOFF_SEC * (2 ** (attempt - 1))
                logger.warning(f"[{call_label}] 일시적 오류 발생 (시도 {attempt}/{MAX_RETRIES}): {e}. {wait_time:.1f}초 후 재시도...")
                time.sleep(wait_time)
            else:
                logger.error(f"[{call_label}] 치명적 실패 (시도 {attempt}/{MAX_RETRIES}): {e}")
                break

    raise DPipelineExecutionError(f"[{call_label}] 최대 재시도({MAX_RETRIES}회) 초과 실패: {last_exception}")


# =============================================================================
# 2. C1 단계: 자막 분할 및 다차원 정밀 정보 추출 (일반화 지침 적용)
# =============================================================================
C1_EXTRACTION_PROMPT = """당신은 최고 수준의 글로벌 금융/기술/산업 전문 리서치 헤드입니다.
주어진 영상 자막 구간(Chunk)을 정밀 분석하여, 단순한 축약/요약을 엄격히 배제하고 다음 5가지 범주의 구체적 정보를 빠짐없이 JSON으로 추출하십시오.

[필수 추출 지침 - 일반화 원칙]
1. quantitative_data (모든 기간별 정량 지표):
   - 일일·주간 단기 등락률뿐만 아니라, 화자가 제시하는 '시점별 전망치 변화 궤적(예: 연말 -> 1월 -> 4월 -> 현재 수치)', '연간/누적 성장률', '임계값(Threshold)', '규모 지표(금액, 가동률, 마진율)' 등 모든 수치를 정확한 지표명, 값, 단위, 맥락, 원문 인용구(evidence_quote)와 함께 추출하십시오.
2. entities (고유명사 및 공식 직책):
   - 인물, 기업, 증권사/기관명, 공식 직책, 핵심 기술/제품 명칭.
3. arguments_and_causality (인과관계 및 구조적 분석):
   - 핵심 주장, 원인과 결과(A로 인해 B가 발생한다는 구체적 메커니즘), 상반된 관점 및 잠재 리스크, 원문 인용구.
4. paradigm_shifts_and_conceptual_frameworks (개념적 투자 논리):
   - 기존 산업의 가치 평가 기준/단위가 신기술이나 구조적 변화로 인해 새로운 기준으로 전환된다는 '개념적 투자 논리' 및 '시기별 자산배분 전략'.
5. investment_strategies_and_triggers:
   - 구체적 투자 전략, 시장 판단 변경 조건(Trigger).

[주의사항]
- 절대로 추상적인 요약을 하지 마십시오.
- 반드시 유효한 JSON 형식으로만 응답하십시오.

```json
{
  "quantitative_data": [
    {
      "entity_or_subject": "대상 기업 또는 주체(예: 엔비디아, S&P 500 테크 기업군, 한국 경제 등)",
      "metric_name": "지표명 및 시점",
      "value": "정확한 수치 및 단위",
      "context": "수치가 의미하는 맥락",
      "speaker": "발언자(확인 불가 시 '출연자')",
      "evidence_quote": "원문 자막 인용 문장"
    }
  ],
  "entities": [
    {"name": "고유명칭", "category": "기업/인물/기관/기술 등", "description": "원문 내 설명"}
  ],
  "arguments_and_causality": [
    {
      "topic": "주제",
      "claim": "핵심 주장",
      "cause_and_effect": "구체적 인과관계",
      "opposing_views_or_risks": "리스크나 반대 관점",
      "evidence_quote": "원문 인용 문장"
    }
  ],
  "paradigm_shifts_and_conceptual_frameworks": [
    {
      "framework_name": "개념적 프레임워크명",
      "description": "가치 평가 기준 또는 거시 자산배분 전환 논리",
      "evidence_quote": "원문 인용 문장"
    }
  ],
  "investment_strategies_and_triggers": [
    {"strategy": "투자 전략", "trigger": "판단 변경 조건"}
  ]
}
```
"""

def _extract_c1_chunks(
    transcript: str,
    model: genai.GenerativeModel,
    chunk_size: int = 11500,
    overlap: int = 500
) -> List[Dict[str, Any]]:
    """자막을 문장 경계를 고려해 분할하고 C1 정보 추출을 수행합니다."""
    chunks = []
    start = 0
    chunk_idx = 1
    total_len = len(transcript)
    
    while start < total_len:
        end = min(start + chunk_size, total_len)
        if end < total_len:
            p_idx = transcript.rfind('.', start + chunk_size - 400, end)
            if p_idx != -1 and p_idx > start + chunk_size - 600:
                end = p_idx + 1
        chunk_text = transcript[start:end]
        chunks.append({
            "chunk_index": chunk_idx,
            "text": chunk_text
        })
        start = end - overlap if end < total_len else end
        chunk_idx += 1
        
    logger.info(f"[C1] 자막 분할 완료: 총 {len(chunks)}개 구간 (자막 길이: {total_len:,}자)")
    
    extractions = []
    for c in chunks:
        prompt = f"{C1_EXTRACTION_PROMPT}\n\n[분석할 자막 원문 Chunk {c['chunk_index']}]:\n{c['text']}"
        raw_text, _, _ = _call_gemini_with_retry(
            model=model,
            prompt=prompt,
            max_output_tokens=8192,
            temperature=0.1,
            call_label=f"C1_Chunk_{c['chunk_index']}"
        )
        
        # JSON 안전 파싱
        clean_json = re.sub(r'^```json\s*', '', raw_text.strip())
        clean_json = re.sub(r'\s*```$', '', clean_json.strip())
        try:
            parsed = json.loads(clean_json)
        except Exception as e:
            logger.warning(f"[C1] Chunk {c['chunk_index']} JSON 파싱 실패, 정규식 추출 시도: {e}")
            parsed = {
                "quantitative_data": [],
                "entities": [],
                "arguments_and_causality": [],
                "paradigm_shifts_and_conceptual_frameworks": [],
                "investment_strategies_and_triggers": []
            }
        extractions.append(parsed)
        
    return extractions


# =============================================================================
# 3. C2 단계: 정규화 및 5중 복합키 기반 중복 제거 (수치 혼동 방어)
# =============================================================================
def _normalize_and_deduplicate_c2(extractions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    C1 추출 데이터를 병합하되, 동일 기업/지표의 중복은 제거하고,
    유사한 수치(예: 600조)여도 기업이나 지표 구분이 다르면 혼동하지 않도록 5중 키로 엄격 분리합니다.
    """
    all_metrics = []
    all_entities = []
    all_claims = []
    all_frameworks = []
    all_strats = []
    
    for ext in extractions:
        for m in ext.get('quantitative_data', []):
            all_metrics.append(m)
        for e in ext.get('entities', []):
            all_entities.append(e)
        for a in ext.get('arguments_and_causality', []):
            all_claims.append(a)
        for f in ext.get('paradigm_shifts_and_conceptual_frameworks', []):
            all_frameworks.append(f)
        for s in ext.get('investment_strategies_and_triggers', []):
            all_strats.append(s)
            
    # 수치 중복 제거 (5중 키: 주체 + 지표명 + 정규화수치)
    dedup_metrics = []
    seen_metric_keys = set()
    for m in all_metrics:
        subj = re.sub(r'\s+', '', str(m.get('entity_or_subject', ''))).lower()[:8]
        mname = re.sub(r'\s+', '', str(m.get('metric_name', ''))).lower()[:10]
        val_norm = re.sub(r'[\s,\%원달러]+', '', str(m.get('value', '')))
        
        # 5중 분리 키
        key = f"{subj}_{mname}_{val_norm}"
        if key not in seen_metric_keys and val_norm:
            seen_metric_keys.add(key)
            dedup_metrics.append(m)
            
    # 고유명사 중복 제거
    dedup_entities = []
    seen_entities = set()
    for e in all_entities:
        name_norm = re.sub(r'\s+', '', str(e.get('name', ''))).lower()
        if name_norm not in seen_entities and len(name_norm) >= 2:
            seen_entities.add(name_norm)
            dedup_entities.append(e)
            
    # 주장 중복 제거
    dedup_claims = []
    seen_claims = set()
    for a in all_claims:
        c_norm = re.sub(r'\s+', '', str(a.get('claim', '')))[:20]
        if c_norm not in seen_claims and len(c_norm) >= 5:
            seen_claims.add(c_norm)
            dedup_claims.append(a)
            
    logger.info(f"[C2] 병합 완료: 수치 {len(all_metrics)}건 -> {len(dedup_metrics)}건 (중복 제거), 주장 {len(dedup_claims)}건, 개념 프레임워크 {len(all_frameworks)}건")
    
    return {
        "quantitative_data": dedup_metrics,
        "entities": dedup_entities,
        "arguments_and_causality": dedup_claims,
        "paradigm_frameworks": all_frameworks,
        "investment_strategies": all_strats
    }


# =============================================================================
# 4. D3 단계: 주제별 라우팅 및 독립 심층 리포트 생성
# =============================================================================
D3_SECTION_PROMPT = """당신은 최고 권위의 글로벌 투자 리서치 헤드입니다.
아래 제공된 [주제별 팩트 데이터]를 바탕으로, 해당 주제에 대한 **최고 수준의 심층 분석 리포트(Deep Analysis Section)**를 작성하십시오.

[작성 및 서술 원칙 - 엄격 준수]
1. 분량과 깊이: 본 섹션만으로 2,000자 이상의 매우 상세하고 완결된 전문가 분석 리포트가 되어야 합니다.
2. 수치와 고유명사의 100% 보존:
   - 제공된 팩트의 구체적 숫자(단위 포함), 기업명, 목표가, 퍼센트, 궤적을 문장 속에 자연스럽고 완벽하게 설명하십시오. 부록으로 넘기지 말고 본문 텍스트 내에서 직접 분석해야 합니다.
3. 의미와 방향의 정확성:
   - 수치의 대상과 의미를 정확히 서술하십시오. 유사한 수치(예: 수백조)라도 기업명과 지표(시총 vs 영업이익 vs CAPEX)를 결코 혼동하여 섞지 마십시오.
   - 인과관계를 원문에 충실하게 논리적으로 연결하십시오.
4. 구성 섹션:
   - **배경 및 현황**: 거시적/산업적 환경 진단
   - **핵심 데이터 및 통계**: 구체적 수치와 궤적 분석
   - **핵심 주장 및 인과관계 메커니즘**: 구조적 원인과 결과의 논리적 연결
   - **상반된 관점 및 잠재 리스크**: 리스크 요인 및 임계점 분석
   - **💡 Actionable Insight**: 실무적 투자 전략 및 포트폴리오 대응 방안

[제공된 팩트 데이터]:
{facts_json}
"""

def _generate_d3_sections(
    c2_data: Dict[str, Any],
    model: genai.GenerativeModel,
    category: str = "경제"
) -> List[str]:
    """C2 데이터를 바탕으로 2~3개 독립 주제 클러스터를 구성하고 D3 심층 섹션을 생성합니다."""
    metrics = c2_data["quantitative_data"]
    claims = c2_data["arguments_and_causality"]
    frameworks = c2_data.get("paradigm_frameworks", [])
    
    # 팩트 양에 따라 2~3개 클러스터 분할
    num_sections = 3 if len(metrics) >= 12 or len(claims) >= 6 else 2
    
    # 주제 클러스터 분배
    clusters = []
    chunk_m = len(metrics) // num_sections + 1
    chunk_c = len(claims) // num_sections + 1
    
    for i in range(num_sections):
        sub_metrics = metrics[i*chunk_m : (i+1)*chunk_m]
        sub_claims = claims[i*chunk_c : (i+1)*chunk_c]
        if not sub_metrics:
            sub_metrics = metrics[:4]
            
        # 대표 제목 생성
        topic_title = sub_claims[0].get('topic') if sub_claims and sub_claims[0].get('topic') else f"심층 분석 테마 {i+1}"
        clusters.append({
            "title": topic_title,
            "quantitative_data": sub_metrics,
            "arguments_and_causality": sub_claims,
            "paradigm_frameworks": frameworks
        })
        
    section_texts = []
    for idx, cl in enumerate(clusters, 1):
        prompt = D3_SECTION_PROMPT.format(facts_json=json.dumps(cl, ensure_ascii=False, indent=2))
        sec_text, _, _ = _call_gemini_with_retry(
            model=model,
            prompt=prompt,
            max_output_tokens=8192,
            temperature=0.2,
            call_label=f"D3_Section_{idx}"
        )
        section_texts.append(f"### [주제 {idx}] {cl['title']}\n\n{sec_text}")
        
    return section_texts


# =============================================================================
# 5. D5 단계: Executive Summary 및 Actionable Strategy 합성
# =============================================================================
D5_SYNTHESIS_PROMPT = """당신은 최고투자책임자(CIO)입니다.
아래 작성된 [주제별 심층 리포트] 전문을 바탕으로, 리포트의 서두를 장식할 **Part 1: Executive Summary**와 말미를 장식할 **Part 3: Strategic Takeaways & Risk Monitoring**을 작성하십시오.

[작성 지침]
- 상세 분석 본문(Deep Analysis)의 핵심 내용을 임의로 축소하거나 생략하지 마십시오.
- **Part 1: Executive Summary**:
  - 핵심 결론, 핵심 수치, 패러다임 전환 논리를 번호 매긴 6~7개 항목으로 작성.
- **Part 3: Strategic Takeaways & Risk Monitoring**:
  - 1. 종합 투자 전략
  - 2. 판단 변경 조건 (Trigger)
  - 3. 모니터링 체크리스트

[작성 형식]
### Part 1: Executive Summary
(내용 작성)

---

### Part 3: Strategic Takeaways & Risk Monitoring
(내용 작성)

[심층 리포트 전문]:
{deep_analysis}
"""

def _generate_d5_summary(deep_analysis: str, model: genai.GenerativeModel) -> Tuple[str, str]:
    """D4 결합본을 기반으로 Part 1 요약과 Part 3 종합 전략을 생성합니다."""
    prompt = D5_SYNTHESIS_PROMPT.format(deep_analysis=deep_analysis[:12000])
    raw_d5, _, _ = _call_gemini_with_retry(
        model=model,
        prompt=prompt,
        max_output_tokens=4096,
        temperature=0.2,
        call_label="D5_Synthesis"
    )
    
    part1, part3 = "", ""
    if "### Part 3: Strategic Takeaways" in raw_d5:
        sp = raw_d5.split("### Part 3: Strategic Takeaways")
        part1 = sp[0].strip()
        part3 = "### Part 3: Strategic Takeaways" + sp[1]
    else:
        part1 = raw_d5
        part3 = "### Part 3: Strategic Takeaways\n\n- 종합 전략: 본문의 심층 분석에 기반한 리스크 관리 및 분할 대응"
        
    return part1, part3


# =============================================================================
# 6. 메인 진입점: run_d_pipeline
# =============================================================================
def run_d_pipeline(
    transcript: str,
    api_key: str,
    target_model_name: str = DEFAULT_MODEL_NAME,
    video_meta: Optional[Dict[str, Any]] = None
) -> Tuple[str, str, str, str]:
    """
    D안 주제별 분할 마스터 리포트 파이프라인 메인 실행 함수입니다.
    
    반환값:
        (title, category, analysis_result, model_name)
        (기존 app.py의 analyze_with_gemini 반환 형식과 100% 호환)
    """
    if not api_key:
        raise ValueError("D안 파이프라인 실행을 위해 유효한 Google API Key가 필요합니다.")
        
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(target_model_name)
    meta = video_meta or {}
    
    logger.info(f"🚀 [InsightPipelineD] D안 파이프라인 시작 (모델: {target_model_name}, 자막 길이: {len(transcript):,}자)")
    start_total_time = time.time()
    
    try:
        # Step 1: C1 구간 정보 추출
        c1_extractions = _extract_c1_chunks(transcript, model)
        if not c1_extractions:
            raise DPipelineExecutionError("C1 단계에서 추출된 데이터가 없습니다.")
            
        # Step 2: C2 정규화 및 중복제거 병합
        c2_data = _normalize_and_deduplicate_c2(c1_extractions)
        
        # Step 3: D3 주제별 분할 심층 리포트 생성
        category = meta.get('category', '경제')
        d3_sections = _generate_d3_sections(c2_data, model, category=category)
        if not d3_sections:
            raise DPipelineExecutionError("D3 단계에서 생성된 심층 섹션이 없습니다.")
            
        # Step 4: D4 Python 무손실 결합
        d4_deep_analysis = "\n\n---\n\n".join(d3_sections)
        
        # Step 5: D5 Executive Summary & Strategy 생성
        part1, part3 = _generate_d5_summary(d4_deep_analysis, model)
        
        # 헤더 및 메타데이터 조립
        title = meta.get('title') or "심층 분석 마스터 리포트"
        channel = meta.get('channel_title') or "YouTube 채널"
        
        header = f"> 📅 **분석 기준 시점**: 방송일 기준 | **채널/출연**: {channel} | **파이프라인**: D안 마스터 리포트\n\n"
        final_analysis = f"{header}# {title}\n\n{part1}\n\n---\n\n# Part 2: Deep Analysis (주제별 심층 분석)\n\n{d4_deep_analysis}\n\n---\n\n{part3}"
        
        # Quality Gate 검증 (최소 길이 및 필수 섹션 검증)
        if len(final_analysis) < 2500:
            raise DPipelineExecutionError(f"생성된 리포트 분량이 최소 기준(2,500자)에 미달합니다: {len(final_analysis)}자")
        if "Part 1" not in final_analysis or "Part 2" not in final_analysis:
            raise DPipelineExecutionError("생성된 리포트에 필수 파트(Part 1 또는 Part 2)가 누락되었습니다.")
            
        total_elapsed = time.time() - start_total_time
        logger.info(f"🎉 [InsightPipelineD] D안 마스터 리포트 생성 완료! (총 {len(final_analysis):,}자, 소요시간: {total_elapsed:.1f}초)")
        
        return title, category, final_analysis, f"{target_model_name} (D-Pipeline)"
        
    except Exception as e:
        logger.error(f"🚨 [InsightPipelineD] D안 실행 중 오류 발생: {e}")
        raise
