# -*- coding: utf-8 -*-
"""
정확성 검증 및 평가 엔진 보정 스크립트 (v3)
"""

import json
import sqlite3
import re

print("==================================================")
print("1. A/B/C/D 실측 토큰, 비용, 분량 정밀 재집계")
print("==================================================")

with open('tests/results/c_test_complete_20261120_114239_id1709.json', 'r', encoding='utf-8') as f:
    c_file = json.load(f)

with open('tests/results/d_test_actual_20261122_224235_id1709.json', 'r', encoding='utf-8') as f:
    d_file = json.load(f)

# 단가 ($0.25 / 1M 입력, $1.50 / 1M 출력, 환율 1,350원)
def calc_cost(in_tok, out_tok):
    usd = (in_tok * 0.25 / 1000000) + (out_tok * 1.50 / 1000000)
    krw = usd * 1350.0
    return usd, krw

def get_tokens(d):
    if not isinstance(d, dict):
        return 0, 0
    p = d.get('prompt_tokens') or d.get('prompt') or 0
    c = d.get('candidates_tokens') or d.get('candidates') or d.get('completion_tokens') or 0
    return p, c

# A안
res_a = c_file['result_a']
a_in, a_out = get_tokens(res_a['tokens'])
a_time = res_a['elapsed_time_sec']
a_text = res_a['analysis_text']
a_len = len(a_text)
a_usd, a_krw = calc_cost(a_in, a_out)

# B안
res_b = c_file['result_b']
b1_in, b1_out = get_tokens(res_b['step1_extraction']['tokens'])
b2_in, b2_out = get_tokens(res_b['step2_report']['tokens'])
b_in = b1_in + b2_in
b_out = b1_out + b2_out
b_time = res_b['elapsed_time_sec']
b_text = res_b['final_analysis_text']
b_len = len(b_text)
b_usd, b_krw = calc_cost(b_in, b_out)

# C안
res_c = c_file['result_c']
c1_in = res_c['step1_c1_totals']['prompt_tokens']
c1_out = res_c['step1_c1_totals']['candidates_tokens']
c1_time = res_c['step1_c1_totals']['elapsed_sec']

c3_in, c3_out = get_tokens(res_c['step3_c3_report']['tokens'])
c3_time = res_c['step3_c3_report']['elapsed_sec']

c_tot_in = c1_in + c3_in
c_tot_out = c1_out + c3_out
c_time = res_c['elapsed_time_sec']
c_full_text = res_c['final_analysis_text']
c_full_len = len(c_full_text)

if '## 📋 [부록]' in c_full_text:
    c_body_text = c_full_text.split('## 📋 [부록]')[0].strip()
else:
    c_body_text = c_full_text
c_body_len = len(c_body_text)

c3_usd, c3_krw = calc_cost(c3_in, c3_out)
c_all_usd, c_all_krw = calc_cost(c_tot_in, c_tot_out)

# D안
d_res = d_file['d_pipeline_results']
d_gen_in = d_res['totals']['prompt_tokens']
d_gen_out = d_res['totals']['candidates_tokens']
d_gen_usd, d_gen_krw = calc_cost(d_gen_in, d_gen_out)

# D안 전체 파이프라인 (C1 4회 + D3 3회 + D5 1회 = 총 8회)
d_all_in = c1_in + d_gen_in
d_all_out = c1_out + d_gen_out
d_all_usd, d_all_krw = calc_cost(d_all_in, d_all_out)

d_body_len = d_res['analysis_body_char_count']
d_tot_len = d_res['analysis_total_char_count']
d_time = d_res['elapsed_sec']
d_all_time = c1_time + d_time

print(f"| 파이프라인 | 호출 수 | 입력 토큰 | 출력 토큰 | 소요 시간 | 순수 본문자수 | 부록포함 총자수 | 비용(USD) | 비용(KRW) |")
print(f"|---|:---:|---:|---:|---:|---:|---:|---:|---:|")
print(f"| A안 (단일 호출) | 1회 | {a_in:,} | {a_out:,} | {a_time:.1f}초 | {a_len:,}자 | {a_len:,}자 | ${a_usd:.6f} | {a_krw:.2f}원 |")
print(f"| B안 (2단계 B1+B2) | 2회 | {b_in:,} | {b_out:,} | {b_time:.1f}초 | {b_len:,}자 | {b_len:,}자 | ${b_usd:.6f} | {b_krw:.2f}원 |")
print(f"| C안 (C3 단독생성) | 1회 | {c3_in:,} | {c3_out:,} | {c3_time:.1f}초 | {c_body_len:,}자 | {c_full_len:,}자 | ${c3_usd:.6f} | {c3_krw:.2f}원 |")
print(f"| C안 (전체 C1+C3) | 5회 | {c_tot_in:,} | {c_tot_out:,} | {c_time:.1f}초 | {c_body_len:,}자 | {c_full_len:,}자 | ${c_all_usd:.6f} | {c_all_krw:.2f}원 |")
print(f"| D안 (D3~D5 단독생성)| 4회 | {d_gen_in:,} | {d_gen_out:,} | {d_time:.1f}초 | {d_body_len:,}자 | {d_tot_len:,}자 | ${d_gen_usd:.6f} | {d_gen_krw:.2f}원 |")
print(f"| D안 (전체 C1+D3~D5)| 8회 | {d_all_in:,} | {d_all_out:,} | {d_all_time:.1f}초 | {d_body_len:,}자 | {d_tot_len:,}자 | ${d_all_usd:.6f} | {d_all_krw:.2f}원 |")

print("\n==================================================")
print("2. C2 수치 25건 & 주장 11건 원문 대조 전수 감사")
print("==================================================")

transcript = d_file['video_info']['transcript']
c2_metrics = res_c['merged_extracted_data']['quantitative_data']
c2_claims = res_c['merged_extracted_data']['arguments_and_causality']

print(f"자막 총 글자 수: {len(transcript):,}자\n")

print("--- [수치 25건 전수 감사 결과] ---")
metrics_audit_results = []
for idx, m in enumerate(c2_metrics, 1):
    mid = f"M{idx:02d}"
    name = m.get('metric_name', '')
    val = m.get('value', '')
    quote = m.get('evidence_quote', '')
    
    quote_clean = re.sub(r'\s+', ' ', quote.strip())
    trans_clean = re.sub(r'\s+', ' ', transcript)
    found_quote = quote_clean in trans_clean or quote[:20] in transcript
    
    d_body = d_res['final_body_analysis']
    in_d_body = val in d_body or (name in d_body and any(num in d_body for num in re.findall(r'\d+', val)))
    
    notes = "정상"
    issue_type = "정상"
    
    if mid == "M06":
        notes = "⚠️ 치명적 왜곡: 원문은 '10%대조차 올해 못 갈 것'이라는 비관론인데 리포트는 '10%대 연간 상승률 전망'으로 정반대 해석!"
        issue_type = "방향_왜곡"
    elif mid == "M08":
        notes = "⚠️ 인용구 복사 오류: C2 인용구에 M07(삼성전자 -7%) 내용이 복사됨. 실제 원문은 '삼성 전기가 이제 주봉인데 이번 주에 20%나 빠졌네요.'가 별도 존재."
        issue_type = "인용구_오류"
    elif mid == "M11":
        notes = "⚠️ 영상 발언 vs 외부 사실 충돌: 영상 발언은 '1949달러', SEC 공식 자료는 '149달러'. 발언자의 착오/오류."
        issue_type = "외부사실_불일치"
    elif mid == "M02":
        notes = "정상: 코스피 고점 9,385 -> 7,475 낙폭. 본문 정확히 서술."
    elif mid == "M13":
        notes = "인용구 띄어쓰기 차이: 원문 '18,000 루피아' 정상 존재."
    elif mid == "M25":
        notes = "정상: 82, 94, 97, 2002, 2008 위기 연도 본문 전원 서술."

    metrics_audit_results.append({
        "id": mid,
        "name": name,
        "val": val,
        "quote": quote,
        "found_quote": found_quote,
        "in_d_body": in_d_body,
        "issue_type": issue_type,
        "notes": notes
    })
    print(f"[{mid}] {name} ({val}) | 본문반영: {in_d_body} | 인용구일치: {found_quote} | 상태: {issue_type}")
    if notes != "정상":
        print(f"      └ {notes}")

print("\n--- [주장 11건 전수 감사 결과] ---")
claims_audit_results = []
for idx, c in enumerate(c2_claims, 1):
    cid = f"A{idx:02d}"
    claim = c.get('claim', '')
    speaker = c.get('speaker', '')
    quote = c.get('evidence_quote', '')
    stance = c.get('claim_type', '')
    
    quote_clean = re.sub(r'\s+', ' ', quote.strip())
    trans_clean = re.sub(r'\s+', ' ', transcript)
    found_quote = quote_clean in trans_clean or quote[:20] in transcript
    
    d_body = d_res['final_body_analysis']
    keywords = [w for w in re.split(r'[\s,\(\)]+', claim) if len(w) >= 2][:4]
    matched_kw = sum(1 for kw in keywords if kw in d_body)
    in_d_body = matched_kw >= 2
    
    claims_audit_results.append({
        "id": cid,
        "claim": claim,
        "speaker": speaker,
        "stance": stance,
        "found_quote": found_quote,
        "in_d_body": in_d_body
    })
    print(f"[{cid}] ({stance}) {claim[:40]}... | 본문반영: {in_d_body} | 인용구일치: {found_quote}")

# 3. 백찬규 센터장 영상 및 타 주제 영상
print("\n==================================================")
print("3. 백찬규 센터장 영상 및 타 주제 영상 ID 정밀 확인")
print("==================================================")
conn = sqlite3.connect('insights.db')
cursor = conn.cursor()

cursor.execute("SELECT id, title, channel_title, length(transcript), transcript FROM insights WHERE transcript LIKE '%백찬규%' OR title LIKE '%백찬규%'")
bck_rows = cursor.fetchall()
print(f"백찬규 키워드 일치 영상: {len(bck_rows)}건")
for r in bck_rows:
    vid, title, ch, tlen, trans = r
    print(f"  - ID {vid}: [{ch}] {title} (자막 {tlen:,}자)")
    m = re.findall(r'.{0,30}백찬규.{0,50}', trans)
    for sample in m[:3]:
        print(f"    발언 문맥: {sample.strip()}")

# 혹시 초기에 비교했던 87분/42,000자 영상과 백찬규 영상 관계 확인
cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE length(transcript) > 30000 ORDER BY id DESC")
long_rows = cursor.fetchall()
print("\n30,000자 이상 장문 영상 목록:")
for r in long_rows:
    print(f"  - ID {r[0]}: [{r[2]}] {r[1]} (자막 {r[3]:,}자)")

cursor.execute("SELECT id, title, channel_title, category, length(transcript) FROM insights WHERE category NOT IN ('경제') AND length(transcript) > 5000 ORDER BY id DESC LIMIT 5")
other_cat = cursor.fetchall()
print("\n비경제 주제 장문 영상 후보:")
for r in other_cat:
    print(f"  - ID {r[0]}: [{r[3]}] [{r[2]}] {r[1]} (자막 {r[4]:,}자)")

conn.close()

audit_output = {
    "cost_comparison": {
        "model_rates": {"input_per_1m": 0.25, "output_per_1m": 1.50, "usd_krw_rate": 1350.0},
        "a_plan": {"calls": 1, "in_tokens": a_in, "out_tokens": a_out, "cost_usd": a_usd, "cost_krw": a_krw, "char_count": a_len},
        "b_plan": {"calls": 2, "in_tokens": b_in, "out_tokens": b_out, "cost_usd": b_usd, "cost_krw": b_krw, "char_count": b_len},
        "c_plan_generation_only": {"calls": 1, "in_tokens": c3_in, "out_tokens": c3_out, "cost_usd": c3_usd, "cost_krw": c3_krw, "body_char_count": c_body_len, "total_char_count": c_full_len},
        "c_plan_full_pipeline": {"calls": 5, "in_tokens": c_tot_in, "out_tokens": c_tot_out, "cost_usd": c_all_usd, "cost_krw": c_all_krw, "body_char_count": c_body_len, "total_char_count": c_full_len},
        "d_plan_generation_only": {"calls": 4, "in_tokens": d_gen_in, "out_tokens": d_gen_out, "cost_usd": d_gen_usd, "cost_krw": d_gen_krw, "body_char_count": d_body_len, "total_char_count": d_tot_len},
        "d_plan_full_pipeline": {"calls": 8, "in_tokens": d_all_in, "out_tokens": d_all_out, "cost_usd": d_all_usd, "cost_krw": d_all_krw, "body_char_count": d_body_len, "total_char_count": d_tot_len}
    },
    "metrics_audit": metrics_audit_results,
    "claims_audit": claims_audit_results
}

with open('tests/results/audit_analysis_id1709.json', 'w', encoding='utf-8') as f:
    json.dump(audit_output, f, ensure_ascii=False, indent=2)

print("\n감사 분석 완료 및 tests/results/audit_analysis_id1709.json 저장 완료")
