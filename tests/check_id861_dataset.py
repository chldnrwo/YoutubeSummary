# -*- coding: utf-8 -*-
import json
import sqlite3

gt_path = 'tests/results/id861_ground_truth.json'
with open(gt_path, 'r', encoding='utf-8') as f:
    gt_data = json.load(f)
print(f"GT 항목 수: {len(gt_data)}")
for idx, item in enumerate(gt_data):
    if isinstance(item, dict):
        print(f"[{item.get('id', idx)}] ({item.get('category')}): {item.get('fact', '')[:80]}...")
    else:
        print(f"[{idx}]: {item}")

d_path = 'tests/results/d_test_actual_20261122_234142_id861.json'
with open(d_path, 'r', encoding='utf-8') as f:
    d_data = json.load(f)
print("\nD안 테스트 파일 키:", list(d_data.keys()))
if "c2_normalized_facts" in d_data:
    c2 = d_data["c2_normalized_facts"]
    print("C2 키:", list(c2.keys()))
    for k in c2.keys():
        print(f"  - {k}: {len(c2[k])}건")

conn = sqlite3.connect('insights.db')
conn.row_factory = sqlite3.Row
c = conn.cursor()
c.execute("SELECT id, video_id, title, model_name, length(transcript) as t_len, length(analysis_result) as a_len FROM insights WHERE id = 861")
row = c.fetchone()
if row:
    print(f"\n[DB 레코드 ID 861] 모델: {row['model_name']} | 자막: {row['t_len']}자 | 기존 분석: {row['a_len']}자 | 제목: {row['title']}")
conn.close()
