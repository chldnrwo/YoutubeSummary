# -*- coding: utf-8 -*-
import json
from google import genai
from google.genai import types

with open('config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)

client = genai.Client(api_key=cfg['GOOGLE_API_KEY'])

test_candidates = [
    ("E1", "gemini-3.1-flash-lite", types.ThinkingLevel.MINIMAL),
    ("E2", "gemini-3.1-flash-lite", types.ThinkingLevel.MEDIUM),
    ("E3", "gemini-3.5-flash-lite", types.ThinkingLevel.MEDIUM),
    ("E4", "gemini-3.8-flash", types.ThinkingLevel.MEDIUM),
]

print("=== E1~E4 모델 및 Thinking 설정 호출 사전 검증 ===")
for code, model_id, level in test_candidates:
    try:
        config = types.GenerateContentConfig(
            temperature=0.1,
            max_output_tokens=500,
            thinking_config=types.ThinkingConfig(
                thinking_level=level,
                include_thoughts=True
            )
        )
        resp = client.models.generate_content(
            model=model_id,
            contents="Say 'OK: verified' and your model identity in 1 sentence.",
            config=config
        )
        usage = resp.usage_metadata
        in_tok = getattr(usage, 'prompt_token_count', 0)
        out_tok = getattr(usage, 'candidates_token_count', 0)
        think_tok = getattr(usage, 'thinking_token_count', 0) if hasattr(usage, 'thinking_token_count') else 0
        finish = resp.candidates[0].finish_reason if resp.candidates else "NONE"
        print(f"✅ [{code}] {model_id} (Thinking: {level}) 성공!")
        print(f"    응답: {resp.text.strip()}")
        print(f"    토큰: 입력 {in_tok}, 출력 {out_tok}, 사고(Thinking) {think_tok} | finish: {finish}")
    except Exception as e:
        print(f"❌ [{code}] {model_id} (Thinking: {level}) 실패: {e}")
