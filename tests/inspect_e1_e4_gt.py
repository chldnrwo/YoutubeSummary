# -*- coding: utf-8 -*-
import json

with open('tests/results/e1_e4_comparison_20261124_182416_ID_861.json', 'r', encoding='utf-8') as f:
    d = json.load(f)

print("=== E1~E4 GT10대 항목 전수 대조표 ===")
print(f"{'GT ID':<6} | {'지표명':<25} | {'E1(3.1-Min)':<12} | {'E2(3.1-Med)':<12} | {'E3(3.5-Med)':<12} | {'E4(3.8-Med)':<12}")
print("-" * 85)

for idx in range(10):
    g_info = d['E4']['evaluation']['gt_details'][idx]
    gid = g_info['gt_id']
    name = g_info['name'][:20]
    
    e1_s = "O" if d['E1']['evaluation']['gt_details'][idx]['strict_match'] else ("△" if d['E1']['evaluation']['gt_details'][idx]['loose_match'] else "X")
    e2_s = "O" if d['E2']['evaluation']['gt_details'][idx]['strict_match'] else ("△" if d['E2']['evaluation']['gt_details'][idx]['loose_match'] else "X")
    e3_s = "O" if d['E3']['evaluation']['gt_details'][idx]['strict_match'] else ("△" if d['E3']['evaluation']['gt_details'][idx]['loose_match'] else "X")
    e4_s = "O" if d['E4']['evaluation']['gt_details'][idx]['strict_match'] else ("△" if d['E4']['evaluation']['gt_details'][idx]['loose_match'] else "X")
    
    print(f"{gid:<6} | {name:<25} | {e1_s:<12} | {e2_s:<12} | {e3_s:<12} | {e4_s:<12}")

print("\n=== E4가 보존한 9대 항목 판정 내역 ===")
for g in d['E4']['evaluation']['gt_details']:
    print(f"[{g['gt_id']}] {g['name']} ({g['value']}) -> {g['verdict']}")
