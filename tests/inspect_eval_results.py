# -*- coding: utf-8 -*-
import json

with open('tests/results/fair_evaluation_20261124_180330_id861.json', 'r', encoding='utf-8') as f:
    d = json.load(f)

print("=== 1. 비교 메트릭 ===")
print(json.dumps(d['comparison_metrics'], ensure_ascii=False, indent=2))

print("\n=== 2. GT 상세 결과 ===")
for k in ['current_a', 'a_plus', 'improved_d']:
    audits = d['gt_audit_comparison'].get(k, [])
    print(f"\n--- [{k}] ---")
    for a in audits:
        strict = "O" if a.get('strict_match') else "X"
        loose = "O" if a.get('loose_match') else "X"
        print(f"  [{a.get('gt_id')}] 엄격:{strict} 단순:{loose} | {a.get('name')}: {a.get('verdict')}")

print("\n=== 3. 생성된 본문 앞부분 확인 ===")
for k in ['current_a', 'a_plus', 'improved_d']:
    body = d['full_reports'].get(k, '')
    print(f"\n[{k} 본문 ({len(body)}자)]:\n{body[:400]}...\n")
