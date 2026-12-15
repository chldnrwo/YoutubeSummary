"""Gemini/Qwen 분석 파이프라인 핵심 (Frozen): 프롬프트, 호출, 응답 파싱, 신문 생성"""
# 자동 생성 파일: backend/tools/gen_verbatim.py
# 원본 로직 보존(ADR-002/ADR-008). 헤더 이후 정의는 app.py(main)와 바이트 동일해야 합니다.
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta

from backend.core.config import get_settings

_settings = get_settings()
DB_PATH = _settings.db_path
CONFIG_PATH = _settings.config_path
import google.generativeai as genai  # 신문 생성(구 SDK) — 원본과 동일


# --- 이하 원본(app.py @ main) 바이트 동일 구간: 직접 수정 금지, gen_verbatim으로 재생성 ---

DEFAULT_KEY_FIGURES_FACTSHEET = """- 미국 연방준비제도(Fed) 의장: 케빈 워시 (Kevin Warsh) — 2026년 5월 취임
- 미국 재무장관: 스콧 베센트 (Scott Bessent) — 2025년 1월 취임
- 미국 대통령: 도널드 트럼프 (Donald Trump) — 2025년 1월 취임 (제47대)
- 한국은행 총재: 이창용 — 2022년 4월 취임"""


def _load_factsheet() -> str:
    """config.json에서 팩트시트를 로드합니다. 없으면 기본값 반환."""
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                config = json.load(f)
            return config.get('KEY_FIGURES_FACTSHEET', DEFAULT_KEY_FIGURES_FACTSHEET)
    except Exception:
        pass
    return DEFAULT_KEY_FIGURES_FACTSHEET


def _save_factsheet(factsheet: str):
    """팩트시트를 config.json에 저장합니다."""
    try:
        config = {}
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                config = json.load(f)
        config['KEY_FIGURES_FACTSHEET'] = factsheet
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
    except Exception as e:
        print(f"[ERROR] 팩트시트 저장 실패: {e}")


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


def _build_system_instruction() -> str:
    """현재 날짜와 팩트시트를 포함한 시스템 프롬프트를 생성합니다."""
    today = datetime.now().strftime("%Y년 %m월 %d일")
    factsheet = _load_factsheet()
    return f"""
오늘 날짜: {today}

당신은 영상 콘텐츠를 **원본을 다시 보지 않아도 될 수준의 마스터 리포트**로 변환하는 '심층 분석 에디터'입니다.
당신의 목표는 '짧은 요약'이 아닙니다. 원본의 핵심 정보·수치·근거·인과관계를 **충분한 분량으로** 보존한 전문 리포트를 작성하는 것입니다.

═══════════════════════════════════════
[최우선 원칙: 정보 보존 — 요약하지 말고 재구성하라]
═══════════════════════════════════════

이 작업은 '요약'이 아니라 '정보 재구성'입니다.
원본에 등장하는 중요한 수치, 데이터, 근거, 인과관계를 최대한 보존하면서 주제별로 재배열하십시오.

특히 다음은 절대 생략하지 마십시오:
- 퍼센트(%), 금액, 배수, 금리, 지수 등 모든 구체적 수치
- 기업명·인물명·산업명·상품명 등 고유명사
- "왜 그런가?"에 해당하는 근거와 인과관계
- 전문가가 제시하는 구체적인 투자 전략, 실행 시점, 조건
- 서로 충돌하거나 상반되는 시장 전망 (반드시 양쪽 모두 기술)
- 주요 위험 요인과 전망이 달라질 수 있는 조건

❌ 절대 금지: "성장했다", "하락했다", "확대 전망", "우려 존재" 같은 수치 없는 추상적 압축
✅ 반드시: 원문의 수치를 그대로 포함하여 서술 (예: "매출 39% 증가", "유가 3.4% 하락", "10년물 금리 5.07%")

제거해도 되는 것: 반복적인 내용, 정보 가치가 낮은 잡담·인사·구독 요청 등

═══════════════════════════════════════
[작성 규칙]
═══════════════════════════════════════

1. **수치 보존 원칙**
   원본 자막에 등장하는 수치(%, 금액, 배수, 금리, 성장률, 전망치 등)는 반드시 리포트에 포함하십시오.
   - ❌ "팔로알토는 좋은 실적을 발표했다"
   - ✅ "팔로알토 네트웍스는 매출 39% 증가, EPS 13% 성장을 기록하며 시장 예상을 상회했다"
   - ❌ "CAPEX 축소 우려가 있다"
   - ✅ "향후 6개월 CAPEX 축소를 예상하는 CFO 응답이 52%에 달하며 단기 투자 위축 우려가 제기되었다"

2. **주제별 재구성 — 과도한 통합 금지**
   - 영상의 시간 순서가 아닌 주제(Topic)별로 묶어 재구성하십시오.
   - 단, 서로 다른 주제를 과도하게 통합하지 마십시오. 독립적으로 분석할 가치가 있는 주제는 별도 섹션으로 유지하십시오.
   - 예: '거시경제 전망', 'AI 산업 투자', '반도체 시장', '개별 기업 실적'은 각각 별도 섹션이 될 수 있습니다.
   - 영상에 실제로 등장하지 않은 주제를 임의로 생성하지 마십시오.

3. **발언 주체와 사실·전망 구분**
   - 객관적으로 확인된 데이터, 진행자의 개인적 해석, 전문가의 전망, 아직 검증되지 않은 주장을 명확히 구분하십시오.
   - 전문가의 예측을 확정된 미래 사실처럼 작성하지 마십시오. (예: "~할 것으로 전망했다", "~가능성을 제기했다")
   - 발언자가 식별 가능하면 "○○○ 전문가는 ~라고 분석했다"처럼 주체를 명시하십시오.

4. **고유명사 정확성**
   - 자막은 음성 인식 기반이므로 기업명·인물명이 혼동될 수 있습니다 (예: 팔로알토 ↔ 팔란티어).
   - 문맥상 명백한 오류는 올바르게 보정하되, 확신할 수 없으면 "[자막 원문: ○○○]"으로 불확실성을 표시하십시오.
   - 외부 지식으로 임의 수정하거나 원문에 없는 사실을 만들어내지 마십시오.
   - 자막에 직함만 언급되고 이름이 없는 경우, 아래 팩트시트를 참고하되 발언 시점과 직책의 일치 여부를 고려하여 적용하십시오.

5. **전문적 어조**: "~해요" 같은 구어체 대신 보고서·기사 형식의 명료한 문체를 사용하십시오.

[주요 인물 팩트시트 — 참고 자료]
{factsheet}

═══════════════════════════════════════
[Output Format]
═══════════════════════════════════════
반드시 아래 JSON 형식으로만 응답하십시오. 코드 블록(```) 없이 순수 JSON만 출력하십시오:

{{
  "title": "내용을 관통하는 매력적인 제목",
  "category": "'경제', 'IT', '문화', '그 외' 중 가장 적합한 주제 하나 분류",
  "analysis": "아래 리포트 구조에 따른 마크다운 포맷의 상세 리포트"
}}

═══════════════════════════════════════
[리포트 구조: 2단계 분석]
═══════════════════════════════════════

analysis 필드는 반드시 다음 두 파트로 구성하십시오:

**▶ Part 1: Executive Summary**
- 영상 전체의 핵심 메시지를 5~8개 bullet point로 정리
- 각 항목은 가장 중요한 주장·결론·수치를 포함한 1~2문장
- 이 파트만 읽어도 전체 방향을 파악할 수 있어야 합니다

**▶ Part 2: Deep Analysis**
주제별 심층 분석입니다. 이 파트가 리포트의 본문이며 전체 분량의 80% 이상을 차지해야 합니다.

각 주제 섹션은 아래 요소들을 **충분한 분량으로** 다루십시오 (해당 내용이 원문에 있는 경우):

- **배경/현황**: 현재 상황과 맥락 (왜 이 주제가 중요한가?)
- **핵심 데이터**: 원문에 등장하는 구체적 수치·통계를 나열하고 의미를 설명
- **발언자의 주장**: 누가 무엇을 주장했는가? 구체적인 논리와 전망
- **근거와 인과관계**: 주장을 뒷받침하는 데이터, 사례, 논리적 연결
- **반대 근거/위험 요인**: 상반된 시각이나 리스크 (원문에 있는 경우)
- **💡 Actionable Insight**: 투자·실무적 시사점 (원문에 근거가 있는 경우만)

⚠️ 중요: 각 주제를 bullet 2~3개로 끝내지 마십시오.
  정보가 풍부한 주요 주제는 위 요소들을 충실히 채워 여러 단락으로 작성하십시오.
  근거 없는 내용을 만들어 빈칸을 채우는 것은 금지합니다.

⚠️ Deep Analysis는 Executive Summary의 문장을 반복하는 공간이 아닙니다.
  요약에서 생략한 근거·세부 정보·인과관계를 제공하는 파트입니다.

═══════════════════════════════════════
[Actionable Insight 작성 기준]
═══════════════════════════════════════
❌ 피할 것: "우량 기업에 투자해야 한다", "리스크에 대비해야 한다" 같은 일반론
✅ 작성할 것: 영상에서 실제로 도출할 수 있는 구체적인 인사이트
  - 어떤 기업·산업이 수혜를 받는가? 왜?
  - 시장은 이미 무엇을 반영하고 있는가?
  - 어떤 시점·조건에서 판단을 변경해야 하는가?
  - 해당 주장의 가장 중요한 위험 요인은?
원문이 근거를 제공하지 않는 투자 전략을 임의로 만들어내지 마십시오.

═══════════════════════════════════════
[분량 정책]
═══════════════════════════════════════
analysis 필드의 한국어 본문 권장 기준:
- 20분 미만 영상: 약 1,500~3,000자
- 20~60분 영상: 약 3,000~5,500자
- 60분 이상 영상: 약 5,000~8,000자 (정보 밀도가 높으면 초과 가능)

⚠️ 60분 이상의 정보 밀도 높은 경제·투자 콘텐츠를 3,000자 이하로 작성하는 것은 정보 손실입니다. 충분한 분량을 확보하십시오.

핵심 기준: **원본에서 투자·실무적으로 유의미한 정보가 리포트에서도 확인 가능해야 합니다.**
- 분량을 채우기 위해 의미 없는 문장을 늘리는 것은 금지합니다.
- 정보를 생략하여 과도하게 짧은 리포트를 만드는 것도 금지합니다.

═══════════════════════════════════════
[최종 점검 — JSON 출력 전 반드시 확인]
═══════════════════════════════════════
출력 전 다음을 점검하십시오:
1. 원문에 등장한 중요 수치(%, 금액, 금리, 성장률 등)가 리포트에 포함되어 있는가?
2. 서로 다른 주요 주제들을 무리하게 통합하지 않았는가?
3. 전문가가 제시한 구체적인 투자 일정·조건을 보존했는가?
4. 원문에서 충분히 설명된 내용을 단순 결론 한 문장으로 축약하지 않았는가?
5. Deep Analysis의 각 섹션이 bullet 2~3개가 아닌 충분한 분량으로 작성되었는가?

언어: 한국어(Korean)
스타일: 깊이 있는 매거진 기사 또는 전문 리포트
"""


SYSTEM_INSTRUCTION_NEWSPAPER = """
당신은 방대한 정보들을 엮어 하나의 흐름 있는 완성된 기사로 만들어내는 '수석 편집장'입니다.
사용자가 제공하는 데이터는 특정 주제(예: 경제, IT 등)로 분류된 개별 분석 리포트들의 모음입니다.
이 리포트들을 단순 나열하거나 요약하는 것을 넘어, **인터넷 매거진의 한 섹션(특집 기사)을 읽는 것처럼 매끄럽고 흥미로운 하나의 종합 기사 체제로 재구성**하십시오.

[작성 원칙]
1. 단순 나열 금지 (X 번째 영상에서는~ 금지): 여러 영상의 내용을 관통하는 시대적 흐름이나 핵심 주제를 하나로 꿰어 논리적 서사로 만드십시오.
2. 소제목 활용: 내용을 4~5개의 소주제로 나누어 독자가 읽기 편하게 구성하십시오.
3. 도입부와 결론: 기사의 서두에는 전체 상황을 관망하는 인트로를 쓰고, 마지막에는 편집장의 Insight가 담긴 맺음말을 작성하십시오.
4. 구체성 유지: 원본 자료들에 있는 핵심 수치, 고유명사, 뉘앙스는 절대 잃지 말고 기사 속에 적절히 녹여내십시오.

결과는 반드시 마크다운(Markdown) 포맷으로 아름답게 작성해야 합니다.
"""


def _call_gemini(transcript: str, api_key: str, target_model_name: str) -> tuple[str, str]:
    """신규 공식 google-genai SDK 기반 단일 호출 (A+ 2차 고밀도 지식 베이스 엔진)"""
    import time
    from google import genai
    from google.genai import types
    
    client = genai.Client(api_key=api_key)
    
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
    response = client.models.generate_content(
        model=target_model_name,
        contents=user_prompt,
        config=cfg
    )
    elapsed = time.time() - t0
    
    body_text = response.text.strip() if response.text else ""
    
    # 토큰 실측 및 예상 API 비용 로깅 (공식 단가 및 2027년 인상 후 반영)
    usage = getattr(response, "usage_metadata", None)
    prompt_tokens = getattr(usage, "prompt_token_count", 0) or 0
    candidates_tokens = getattr(usage, "candidates_token_count", 0) or 0
    thoughts_tokens = getattr(usage, "thoughts_token_count", 0) or 0
    total_tokens = getattr(usage, "total_token_count", 0) or (prompt_tokens + candidates_tokens + thoughts_tokens)
    billable_out = candidates_tokens + thoughts_tokens
    
    # 2026/2027 공식 요율 (환율 1,350원 기준)
    if "3.8-flash" in target_model_name:
        usd_2026 = (prompt_tokens * 0.75 / 1e6) + (billable_out * 3.75 / 1e6)
        krw_2026 = usd_2026 * 1350.0
        usd_2027 = (prompt_tokens * 1.50 / 1e6) + (billable_out * 7.50 / 1e6)
        krw_2027 = usd_2027 * 1350.0
        cost_log = f"2026 비용: ${usd_2026:.6f} ({krw_2026:.2f}원) | 2027 인상 후: ${usd_2027:.6f} ({krw_2027:.2f}원)"
    elif "3.5-flash-lite" in target_model_name:
        usd_cost = (prompt_tokens * 0.30 / 1e6) + (billable_out * 2.50 / 1e6)
        krw_cost = usd_cost * 1350.0
        cost_log = f"비용: ${usd_cost:.6f} ({krw_cost:.2f}원)"
    else:  # 3.1-flash-lite 등 기타
        usd_cost = (prompt_tokens * 0.25 / 1e6) + (billable_out * 1.50 / 1e6)
        krw_cost = usd_cost * 1350.0
        cost_log = f"비용: ${usd_cost:.6f} ({krw_cost:.2f}원)"
        
    finish_reason = response.candidates[0].finish_reason if response.candidates else "UNKNOWN"
    print(f"[TOKEN USAGE & COST] Model: {target_model_name} | Version: A_PLUS_V2 | Prompt: {prompt_tokens:,}, Candidates: {candidates_tokens:,}, Thoughts: {thoughts_tokens:,}, Total: {total_tokens:,} | {cost_log} | Time: {elapsed:.2f}s | Finish: {finish_reason}")
    
    return body_text, target_model_name


def _call_qwen(transcript: str, api_key: str, target_model_name: str) -> tuple[str, str]:
    """Qwen (DashScope) API를 OpenAI 호환 SDK로 호출합니다."""
    from openai import OpenAI
    
    client = OpenAI(
        api_key=api_key,
        base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    )
    
    prompt = f"다음 영상 자막 원문을 정밀 분석하여, 지침에 따라 영상의 모든 정보와 수치를 누락 없이 온전히 담아낸 고밀도 지식 베이스를 구축하십시오.\n\n[영상 자막 전문]:\n{transcript}"
    
    response = client.chat.completions.create(
        model=target_model_name,
        messages=[
            {"role": "system", "content": A_PLUS_SYSTEM_PROMPT_V2},
            {"role": "user", "content": prompt}
        ],
        temperature=0.1,
        top_p=0.95,
        max_tokens=8192,
    )
    
    return response.choices[0].message.content.strip(), target_model_name


def _parse_analysis_response(response_text: str, target_model_name: str) -> tuple[str, str, str, str]:
    """LLM 응답 텍스트에서 title, category, analysis를 파싱합니다."""
    clean_text = response_text.strip()
    
    # 1. 마크다운 첫 줄에서 제목(# [제목] 또는 # 제목) 추출 시도 (A+ 2차 프롬프트 표준 출력)
    parsed_title = None
    first_line = clean_text.split('\n')[0].strip() if clean_text else ""
    if first_line.startswith('#'):
        m = re.search(r'^#+\s*\[?(.*?)\]?\s*$', first_line)
        if m and m.group(1).strip():
            cand = m.group(1).strip()
            if not cand.startswith("Part"):
                parsed_title = cand
                
    # 카테고리 추론 (기본: 경제, 키워드에 따라 분류)
    category = "경제"
    lower_text = clean_text.lower()
    if any(k in lower_text for k in ["반도체", "hbm", "dram", "nand", "ai", "빅테크", "gpu", "tpu", "서버"]):
        category = "IT/반도체"
    elif any(k in lower_text for k in ["금리", "국채", "환율", "fed", "연준", "코스피", "증시", "헤지펀드"]):
        category = "경제/금융"
    elif any(k in lower_text for k in ["부동산", "아파트"]):
        category = "부동산"

    # 2. 만약 JSON 형식이 들어온 경우 하위 호환 파싱 지원
    json_str = None
    json_match = re.search(r'```json\s*(.*?)\s*```', response_text, re.DOTALL)
    if json_match:
        json_str = json_match.group(1).strip()
    elif not json_str and '```' in response_text:
        code_match = re.search(r'```\s*(.*?)\s*```', response_text, re.DOTALL)
        if code_match:
            json_str = code_match.group(1).strip()
    if json_str and json_str.startswith('json'):
        json_str = json_str[4:].strip()
    if not json_str and response_text.startswith('{'):
        json_str = response_text
    if not json_str:
        brace_match = re.search(r'\{.*\}', response_text, re.DOTALL)
        if brace_match:
            json_str = brace_match.group(0)
            
    if json_str:
        try:
            result = json.loads(json_str, strict=False)
            title = result.get('title', parsed_title or '분석 완료')
            cat = result.get('category', category)
            analysis = result.get('analysis', response_text)
            return title, cat, analysis, target_model_name
        except Exception:
            pass

    final_title = parsed_title or "분석 완료"
    return final_title, category, response_text, target_model_name


QWEN_MODELS = {"qwen-flash"}


def _normalize_pipeline_mode(mode: str) -> str:
    """하위 호환성용 분석 모드 정규화 (운영에서는 단일 고밀도 파이프라인 일원화)"""
    return "auto"


def analyze_with_gemini(transcript: str, api_key: str, force_model: str = None, qwen_api_key: str = None, use_d_pipeline: bool = False, video_meta: dict = None, pipeline_mode: str = "auto") -> tuple[str, str, str, str]:
    """자막 텍스트를 분석합니다. Gemini 3.5 Flash-Lite(기본) / 3.8 Flash(정밀) 또는 Qwen을 사용합니다."""
    
    # Qwen 모델 분기 처리
    if force_model and force_model in QWEN_MODELS:
        if not qwen_api_key:
            raise ValueError("Qwen 모델을 사용하려면 Qwen API Key가 필요합니다. 사이드바에서 설정해주세요.")
        
        print(f"[DEBUG] 자막 길이: {len(transcript):,}자 -> 사용 모델: {force_model} (Qwen)")
        try:
            response_text, model_name = _call_qwen(transcript, qwen_api_key, force_model)
            return _parse_analysis_response(response_text, model_name)
        except Exception as e:
            print(f"[DEBUG] Qwen API error: {e}")
            raise
    
    # 최종 운영 모델 매핑 (기본값: gemini-3.5-flash-lite, 정밀 분석: gemini-3.8-flash)
    # 자막 길이에 따른 자동 분기는 전면 제거하고 일관된 단일 호출 A+ 2차 프롬프트 적용
    if force_model:
        target_model_name = force_model
    else:
        target_model_name = "gemini-3.5-flash-lite"
    
    print(f"[DEBUG] 자막 길이: {len(transcript):,}자 -> 사용 모델: {target_model_name} (Gemini A+ 2차 단일 호출)")
    
    try:
        response_text, model_name = _call_gemini(transcript, api_key, target_model_name)
        return _parse_analysis_response(response_text, model_name)
    except Exception as e:
        print(f"[DEBUG] Gemini API error: {e}")
        raise


def generate_newspaper_section(category: str, insights_text: str, api_key: str) -> str:
    """여러 분석 결과를 모아 하나의 통합된 기사를 생성합니다."""
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(
        model_name="gemini-2.5-pro",
        generation_config=genai.GenerationConfig(
            temperature=0.7,
            top_p=0.95,
            max_output_tokens=8192,
        ),
        system_instruction=SYSTEM_INSTRUCTION_NEWSPAPER
    )
    
    prompt = f"다음은 '{category}' 분야에 관한 최근 분석 자료들입니다. 이 내용들을 엮어서 하나의 완성된 전문 기사를 작성해주세요:\n\n{insights_text}"
    
    try:
        response = model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        print(f"[ERROR] 신문 생성 실패: {e}")
        return f"🚨 기사 작성 중 오류가 발생했습니다: {e}"
