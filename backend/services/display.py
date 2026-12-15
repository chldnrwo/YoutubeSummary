"""
분석 결과 표시용 정규화 (레거시 app.py UI 코드의 데이터 변환 부분을 동일하게 이식)

과거 일부 분석 결과는 JSON 문자열(```json {...}```)로 저장되어 있어, 화면 표시 전에
analysis 필드만 추출합니다. 레거시에는 화면별로 두 가지 변형이 있어 둘 다 보존합니다.
- normalize_for_detail: 상세 화면 (app.py main() 상세 보기 블록)
- normalize_for_summary: 요약 데이터 화면 (app.py "요약 데이터" 블록)
"""
from __future__ import annotations

import json
import re

_PLACEHOLDER_TITLES = ("분석 완료", "분석 결과", "제목 없음")


def normalize_for_detail(title: str | None, analysis_result: str) -> tuple[str, str]:
    title = title if title else "분석 결과"
    display_analysis = analysis_result
    raw = display_analysis.strip()
    if raw.startswith('```'):
        raw = re.sub(r'^```(json)?\s*', '', raw)
    if raw.endswith('```'):
        raw = re.sub(r'\s*```$', '', raw)
    if raw.startswith('{'):
        parsed_ok = False
        try:
            fixed_raw = raw
            if not fixed_raw.endswith('}'):
                if fixed_raw.count('"') % 2 != 0:
                    fixed_raw += '"'
                fixed_raw += '\n}'
            parsed = json.loads(fixed_raw, strict=False)
            if isinstance(parsed, dict):
                if 'analysis' in parsed:
                    display_analysis = parsed['analysis']
                    parsed_ok = True
                if 'title' in parsed and title in _PLACEHOLDER_TITLES:
                    title = parsed['title']
        except Exception:
            pass
        if not parsed_ok:
            analysis_match = re.search(r'"analysis"\s*:\s*"(.*)', raw, re.DOTALL)
            if analysis_match:
                display_analysis = analysis_match.group(1).strip()
                if display_analysis.endswith('```'):
                    display_analysis = display_analysis[:-3].strip()
                if display_analysis.endswith('}'):
                    display_analysis = display_analysis[:-1].strip()
                if display_analysis.endswith('"'):
                    display_analysis = display_analysis[:-1].strip()
                display_analysis = display_analysis.replace('\\"', '"')
            if title in _PLACEHOLDER_TITLES:
                title_match = re.search(r'"title"\s*:\s*"([^"]*)"', raw)
                if title_match:
                    title = title_match.group(1)
        if '\\n' in display_analysis:
            display_analysis = display_analysis.replace('\\n', '\n')
    return title, display_analysis


def normalize_for_summary(analysis_result: str | None) -> str:
    analysis = analysis_result or ""
    display_text = analysis
    raw_analysis = analysis.strip()
    if raw_analysis.startswith('```'):
        raw_analysis = re.sub(r'^```(json)?\s*', '', raw_analysis)
    if raw_analysis.endswith('```'):
        raw_analysis = re.sub(r'\s*```$', '', raw_analysis)
    if raw_analysis.startswith('{'):
        try:
            fixed = raw_analysis
            if not fixed.endswith('}'):
                if fixed.count('"') % 2 != 0:
                    fixed += '"'
                fixed += '\n}'
            parsed = json.loads(fixed, strict=False)
            if isinstance(parsed, dict) and 'analysis' in parsed:
                display_text = parsed['analysis']
        except Exception:
            analysis_match = re.search(r'"analysis"\s*:\s*"(.*)', raw_analysis, re.DOTALL)
            if analysis_match:
                display_text = analysis_match.group(1).strip()
                if display_text.endswith('```'):
                    display_text = display_text[:-3].strip()
                if display_text.endswith('}'):
                    display_text = display_text[:-1].strip()
                if display_text.endswith('"'):
                    display_text = display_text[:-1].strip()
                display_text = display_text.replace('\\"', '"')
    if '\\n' in display_text:
        display_text = display_text.replace('\\n', '\n')
    return display_text


def summary_block(idx: int, title: str | None, video_id: str, channel_title: str | None,
                  published_at: str | None, analysis_result: str | None) -> str:
    """요약 데이터 화면의 항목 텍스트 (레거시 포맷 동일)"""
    title = title if title else f"영상 {video_id[:8]}..."
    channel_name = channel_title or "채널 미상"
    pub_at = published_at
    pub_date_str = pub_at[:10] if pub_at and isinstance(pub_at, str) and len(pub_at) >= 10 else "날짜 미상"
    display_text = normalize_for_summary(analysis_result)
    return f"{'='*60}\n[{idx+1}] {title}\n📺 채널: {channel_name}  |  📅 업로드: {pub_date_str}\n{'='*60}\n\n{display_text}"
