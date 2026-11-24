# -*- coding: utf-8 -*-
import json
import google.generativeai as genai

with open('config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)

genai.configure(api_key=cfg['GOOGLE_API_KEY'])

print("=== 현재 API 키로 접근 가능한 모델 목록 ===")
for m in genai.list_models():
    if 'generateContent' in m.supported_generation_methods:
        name = m.name.replace('models/', '')
        if any(k in name for k in ['flash', 'pro', '3.1', '2.5', '1.5']):
            print(f"- {name} | 입력한도: {m.input_token_limit:,} | 출력한도: {m.output_token_limit:,}")
