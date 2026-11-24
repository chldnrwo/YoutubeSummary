import json

with open('tests/results/c_test_complete_20261120_114239_id1709.json', 'r', encoding='utf-8') as f:
    d = json.load(f)

c2 = d['result_c']['merged_extracted_data']
print(f"총 수치 데이터: {len(c2['quantitative_data'])}개")
for i, m in enumerate(c2['quantitative_data']):
    sc = m.get('source_chunk', '?')
    name = m.get('metric_name', '')
    val = m.get('value', '')
    q = m.get('evidence_quote', '')[:40]
    print(f" {i+1}. [구간 {sc}] {name}: {val} (인용: {q}...)")

print(f"\n총 엔터티: {len(c2['entities'])}개")
for i, e in enumerate(c2['entities']):
    sc = e.get('source_chunk', '?')
    name = e.get('name', '')
    t = e.get('type', '')
    print(f" {i+1}. [구간 {sc}] {name} ({t})")

print(f"\n총 주장/인과: {len(c2['arguments_and_causality'])}개")
for i, a in enumerate(c2['arguments_and_causality']):
    sc = a.get('source_chunk', '?')
    claim = a.get('claim', '')
    print(f" {i+1}. [구간 {sc}] {claim}")

print(f"\n총 전략: {len(c2['investment_strategies_and_triggers'])}개")
for i, s in enumerate(c2['investment_strategies_and_triggers']):
    sc = s.get('source_chunk', '?')
    target = s.get('target', '')
    strat = s.get('strategy_or_condition', '')
    print(f" {i+1}. [구간 {sc}] {target}: {strat}")
