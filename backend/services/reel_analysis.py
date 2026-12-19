"""
인스타그램 릴스 영상 분석 (Gemini File API + count_tokens 사전 검증)

비용 가드 순서: (호출부) 중복 → 길이 → [업로드 → count_tokens → 상한 판정 → (dry-run이면 종료)] → generate 1회.
- Thinking은 모델 계열별로 끄거나 최소화 (include_thoughts=False)
- 기존 유튜브(금융) 프롬프트와 분리된 전용 프롬프트
"""
from __future__ import annotations

import logging
import re
import time

log = logging.getLogger("reel")

REEL_CATEGORY = "AI 활용"
MAX_OUTPUT_TOKENS = 4096
HIGH_RES_TOKEN_FACTOR = 3        # count_tokens가 media_resolution을 반영하지 못하므로 high일 때 보수적으로 곱함
HIGH_RES_TOKENS_PER_SEC = 300    # 영상 1초당 보정 상한 (medium 기본 ~300/s 수준 기준)
UPLOAD_TIMEOUT_S = 120

REEL_SYSTEM_PROMPT = """당신은 인스타그램 릴스에 소개된 'AI 활용 팁·정보'를 검증하고 정리하는 분석가입니다.
영상(화면 글자·자막·음성)과 게시물 캡션을 함께 보고, 과장과 낚시를 걸러 실제로 쓸 수 있는 내용만 남기십시오.
원문에 없는 내용을 지어내지 말고, 확인되지 않으면 "확인 불가"라고 쓰십시오. 언어는 한국어입니다.

반드시 아래 마크다운 형식으로만 출력하십시오 (코드 블록 금지). 첫 줄은 영상 핵심을 담은 제목입니다.

# 제목 (대괄호 없이 한 줄)

## 1. 가치 판정
**[실전 추천]** 또는 **[아이디어 참고]** 또는 **[거품·DM유도]** 중 하나를 고르고 한 줄 근거를 쓰십시오.
- 캡션에 "댓글에 ○○ 남기면 DM으로 보내드려요" 같은 댓글/DM 유도 문구가 있고 정작 영상에 핵심(프롬프트·설정·링크)이 빠져 있으면 반드시 [거품·DM유도]로 판정하고, 무엇이 빠졌는지 명시하십시오.

## 2. 핵심 3줄 요약
1. ...
2. ...
3. ...

## 3. 등장한 툴·모델·URL·프롬프트
- 화면에 나온 도구/모델/서비스명, URL, 단축 링크를 전부 나열하십시오.
- 화면이나 음성에 나온 **프롬프트 원문**은 한 글자도 줄이지 말고 코드 블록으로 그대로 옮기십시오. 작은 글씨도 읽을 수 있는 만큼 텍스트화하고, 읽을 수 없는 부분은 [판독 불가]로 표시하십시오.
- 해당 항목이 없으면 "없음"이라고 쓰십시오.

## 4. 현실적 제약
- 유료 플랜/API 비용 필요 여부
- 편집으로 생략되었을 가능성이 있는 전처리·설정·데이터 준비 단계
- 과장 의심 포인트 (결과 연출, 비교 조건 불공정, 재현 어려움 등)

## 5. 실제 활용 아이디어
2~3가지, 각각 "누가/무엇에/어떻게" 한 줄 이상으로 구체적으로 쓰십시오.
"""


def build_user_prompt(caption: str) -> str:
    cap = (caption or "").strip()[:4000] or "(캡션 없음)"
    return f"다음은 이 릴스 게시물의 캡션 원문입니다.\n\n[캡션]\n{cap}\n\n첨부된 영상을 지침에 따라 분석하십시오."


# ---------------------------------------------------------------- Thinking 설정 (모델 계열별 호환)
def thinking_config(model: str, fallback: bool = False):
    """모델 계열별 최소 추론 설정. fallback=True면 가장 호환성 높은 값(LOW)."""
    from google.genai import types

    m = model.lower()
    if m.startswith("gemini-2.5") or m.startswith("models/gemini-2.5"):
        # 2.5-pro는 thinking을 끌 수 없어 최소 예산(128), flash 계열은 0(끔)
        return types.ThinkingConfig(thinking_budget=128 if "pro" in m else 0, include_thoughts=False)
    if fallback:
        return types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW, include_thoughts=False)
    level = types.ThinkingLevel.LOW if "pro" in m else types.ThinkingLevel.MINIMAL
    return types.ThinkingConfig(thinking_level=level, include_thoughts=False)


def _is_thinking_arg_error(e: Exception) -> bool:
    code = getattr(e, "code", None) or getattr(e, "status_code", None)
    return code == 400 and bool(re.search(r"think", str(e), re.I))


# ---------------------------------------------------------------- File API
def upload_and_wait(client, path: str, timeout_s: float = UPLOAD_TIMEOUT_S):
    """업로드 후 ACTIVE가 될 때까지 대기. 반환된 file 객체의 name으로 호출부가 finally에서 삭제한다."""
    f = client.files.upload(file=path)
    try:
        deadline = time.time() + timeout_s
        while True:
            state = str(getattr(getattr(f, "state", None), "name", getattr(f, "state", "")) or "")
            if state.endswith("ACTIVE") or state == "":
                return f
            if state.endswith("FAILED"):
                raise ValueError("Gemini 영상 처리에 실패했습니다.")
            if time.time() > deadline:
                raise TimeoutError("Gemini 영상 처리 대기 시간 초과")
            time.sleep(2)
            f = client.files.get(name=f.name)
    except BaseException:
        delete_file(client, getattr(f, "name", None))  # 대기 중 실패해도 원격 파일을 남기지 않음
        raise


def delete_file(client, name: str | None) -> None:
    if not name:
        return
    try:
        client.files.delete(name=name)
    except Exception as e:  # 삭제 실패는 분석 결과를 막지 않음 (Gemini는 48시간 후 자동 삭제)
        log.warning("Gemini 원격 파일 삭제 실패 %s: %s", name, e)


# ---------------------------------------------------------------- 토큰 사전 계산
def count_reel_tokens(client, model: str, file, caption: str, duration: float | None, high_res: bool) -> dict:
    """생성 호출 전 예상 입력 토큰. system_instruction을 반영하고, high_res는 count_tokens가 반영하지 못하므로
    보수적 보정치(guard)를 함께 계산한다. 상한 판정은 guard 값으로 한다."""
    from google.genai import types

    user_prompt = build_user_prompt(caption)
    try:
        res = client.models.count_tokens(model=model, contents=[file, user_prompt],
                                         config=types.CountTokensConfig(system_instruction=REEL_SYSTEM_PROMPT))
        counted = int(res.total_tokens or 0)
        sys_mode = "config"
    except Exception as e:
        log.info("count_tokens system_instruction 미지원 → 프롬프트 합산으로 대체: %s", e)
        res = client.models.count_tokens(model=model, contents=[file, REEL_SYSTEM_PROMPT + "\n\n" + user_prompt])
        counted = int(res.total_tokens or 0)
        sys_mode = "inline"
    guard = counted
    if high_res:
        guard = max(counted * HIGH_RES_TOKEN_FACTOR, counted + int((duration or 0) * HIGH_RES_TOKENS_PER_SEC))
    return {"counted": counted, "guard": guard, "system_mode": sys_mode}


# ---------------------------------------------------------------- 생성 (비용 발생 지점 — 호출부에서 1회만)
def generate(client, model: str, file, caption: str, high_res: bool) -> tuple[str, dict]:
    from google.genai import types

    res_level = types.MediaResolution.MEDIA_RESOLUTION_HIGH if high_res else types.MediaResolution.MEDIA_RESOLUTION_MEDIUM

    def cfg(fallback: bool):
        return types.GenerateContentConfig(
            temperature=0.2, max_output_tokens=MAX_OUTPUT_TOKENS, system_instruction=REEL_SYSTEM_PROMPT,
            media_resolution=res_level, thinking_config=thinking_config(model, fallback))

    contents = [file, build_user_prompt(caption)]
    t0 = time.time()
    try:
        response = client.models.generate_content(model=model, contents=contents, config=cfg(False))
    except Exception as e:
        if not _is_thinking_arg_error(e):
            raise
        log.warning("thinking 설정 거부(%s) → LOW로 1회 재시도 (거부된 요청은 과금되지 않음)", e)
        response = client.models.generate_content(model=model, contents=contents, config=cfg(True))
    elapsed = time.time() - t0

    text = response.text.strip() if getattr(response, "text", None) else ""
    if not text:
        raise ValueError("Gemini가 빈 응답을 반환했습니다 (안전 차단 또는 처리 실패).")
    u = getattr(response, "usage_metadata", None)
    usage = {
        "prompt_tokens": getattr(u, "prompt_token_count", 0) or 0,
        "output_tokens": getattr(u, "candidates_token_count", 0) or 0,
        "thoughts_tokens": getattr(u, "thoughts_token_count", 0) or 0,
    }
    print(f"[REEL TOKEN USAGE] Model: {model} | Prompt: {usage['prompt_tokens']:,}, Candidates: {usage['output_tokens']:,}, "
          f"Thoughts: {usage['thoughts_tokens']:,} | Resolution: {'high' if high_res else 'medium'} | Time: {elapsed:.2f}s")
    return text, usage


def parse_title(text: str) -> str:
    first = text.strip().split("\n", 1)[0].strip()
    m = re.match(r"^#+\s*\[?(.*?)\]?\s*$", first)
    t = (m.group(1).strip() if m else "")
    return t[:200] or "인스타 릴스 분석"
