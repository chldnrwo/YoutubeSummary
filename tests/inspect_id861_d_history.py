# -*- coding: utf-8 -*-
import json

with open('tests/results/d_test_actual_20261122_234142_id861.json', 'r', encoding='utf-8') as f:
    d = json.load(f)

print("이전 D안 토큰 및 비용:")
print(json.dumps(d.get('tokens_and_cost'), indent=2))
print("\n이전 D안 GT 감사 결과:")
for g in d.get('ground_truth_audit', []):
    print(f"[{g.get('gt_id')}] {g.get('name')} ({g.get('value')}) -> {g.get('semantic_fidelity')}")
