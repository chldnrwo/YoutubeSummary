# -*- coding: utf-8 -*-
import json

with open('tests/results/fair_evaluation_20261124_180820_id861.json', 'r', encoding='utf-8') as f:
    d = json.load(f)

print("=== 1. 비교 메트릭 전체 ===")
print(json.dumps(d['comparison_metrics'], ensure_ascii=False, indent=2))

print("\n=== 2. GT 상세 매칭 비교표 ===")
gt_list = d['gt_audit_comparison']['gt_list']
for idx, gt in enumerate(gt_list):
    gid = gt['gt_id']
    mname = gt['metric_name']
    val = gt['value']
    
    ca = d['gt_audit_comparison']['current_a'][idx]
    ap = d['gt_audit_comparison']['a_plus'][idx]
    id_d = d['gt_audit_comparison']['improved_d'][idx]
    
    ca_s = "O" if ca['strict_match'] else ("△" if ca['loose_match'] else "X")
    ap_s = "O" if ap['strict_match'] else ("△" if ap['loose_match'] else "X")
    d_s = "O" if id_d['strict_match'] else ("△" if id_d['loose_match'] else "X")
    
    print(f"[{gid}] {gt['entity']} | {mname} ({val})")
    print(f"    최신A안: {ca_s} | A+안: {ap_s} | 개선D안: {d_s}")
    print(f"    - A+판정: {ap['verdict']}")
    print(f"    - D안판정: {id_d['verdict']}")
