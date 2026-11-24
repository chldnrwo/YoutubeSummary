# -*- coding: utf-8 -*-
"""
ID 861 독립 Ground Truth (원문 정답 팩트 목록) 생성 스크립트
인위적 C1 결과가 아닌, 원본 자막 48,184자에서 직접 검증 추출한 15대 핵심 정답 팩트
"""

import sqlite3
import re
import json

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()
cursor.execute("SELECT transcript FROM insights WHERE id = 861")
trans = cursor.fetchone()[0]

ground_truth_id861 = [
    {
        "gt_id": "GT01",
        "category": "수치/종목",
        "entity": "엔비디아",
        "metric_name": "일일 주가 상승률",
        "value": "2.29%",
        "exact_quote": "우리 엔비디아 2.29% 상승했습니다.",
        "context": "미국 증시 기술주 랠리 속 엔비디아 주가 상승폭"
    },
    {
        "gt_id": "GT02",
        "category": "수치/종목",
        "entity": "마이크론",
        "metric_name": "일일 주가 상승률",
        "value": "4.8%",
        "exact_quote": "마이크론 4.8% 오늘 8시 되면 동접자 한 3부대 1로",
        "context": "메모리 반도체 강세 속 마이크론 주가 급등"
    },
    {
        "gt_id": "GT03",
        "category": "수치/종목",
        "entity": "엔비디아",
        "metric_name": "매출총이익률(마진율)",
        "value": "66%",
        "exact_quote": "매출 초기 익률이 66% 무지막지 한 겁니다.",
        "context": "가이던스 상향 및 압도적인 수익성 지표"
    },
    {
        "gt_id": "GT04",
        "category": "수치/매크로",
        "entity": "엔비디아/빅테크",
        "metric_name": "매출 대비 CAPEX 비율",
        "value": "8.9% ~ 9%",
        "exact_quote": "매출 대비해서 KX가 지금 8.9% 9% 거의 과거 대비해서는 뭐 거의 본 적이 없는 그런 성장률",
        "context": "빅테크 AI 설비투자(CAPEX) 강도 및 포워드 EPS 동반 상승"
    },
    {
        "gt_id": "GT05",
        "category": "수치/목표가",
        "entity": "엔비디아 / BofA",
        "metric_name": "목표주가 상향치",
        "value": "300달러 -> 320달러 (현재 226달러)",
        "exact_quote": "엔비디아 뱅크 아메리카에서 목표 주가 300달러에서 320달러로 상향 조종했습니다.",
        "context": "뱅크오브아메리카의 엔비디아 목표가 상향 리포트"
    },
    {
        "gt_id": "GT06",
        "category": "수치/매크로",
        "entity": "미국 국채",
        "metric_name": "10년물 국채 금리",
        "value": "4.48%",
        "exact_quote": "10년물 국채 금리입니다. 4.48. 자, 요거 보세요.",
        "context": "국채 금리 상승에도 불구하고 기술주 랠리가 이어지는 할인율 역설"
    },
    {
        "gt_id": "GT07",
        "category": "수치/종목",
        "entity": "팔로알토 네트웍스",
        "metric_name": "기술적 지표 돌파",
        "value": "200일 이동평균선 돌파 랠리",
        "exact_quote": "팔로알토 네트워스 요즘에 더 사이버보안 요것도 심상치 않아 그죠? 야, 이거 200일선을 높 200일선을 뚫고",
        "context": "사이버보안 테마의 기술적 돌파 및 사상 최고치 랠리 시도"
    },
    {
        "gt_id": "GT08",
        "category": "산업구조/주장",
        "entity": "메모리 3사 (삼성/하이닉스/마이크론)",
        "metric_name": "HBM 증설 집중 및 낸드 공급 제한",
        "value": "HBM/디램 위주 증설, 낸드 증설 제한",
        "exact_quote": "좀 치우칠 수밖에 없는게 HBM에 치우칩니다.",
        "context": "AI 수요로 인해 설비투자가 HBM/디램에 편중되어 낸드 공급 부족 사이클 도래"
    },
    {
        "gt_id": "GT09",
        "category": "산업구조/주장",
        "entity": "클라우드 토큰 경제",
        "metric_name": "토큰 사용량 기반 인프라 평가",
        "value": "비트 단위에서 토큰 단위 경제로 전환",
        "exact_quote": "메모리라든가 뭐 디램이라든가 이런 거는 원래 비트 단위로 계산을 많이 했었거든요. 근데 이제 클라우드 경제로 넘어오면서 토큰",
        "context": "과거 비트그로스 중심 메모리 평가에서 AI 토큰 소모량 기반 수익 모델로 패러다임 전환"
    },
    {
        "gt_id": "GT10",
        "category": "수치/종목",
        "entity": "마이크론",
        "metric_name": "연간 주가 상승률",
        "value": "181%",
        "exact_quote": "자, 76% 마이크론 181% 어 빅테크들 오히려 좀 빅테크가 오히려 좀 쉬어갔다",
        "context": "메모리 슈퍼사이클에 따른 마이크론의 경이적인 연간 상승폭"
    }
]

# 원문 일치 검증
verified_count = 0
for gt in ground_truth_id861:
    q = gt['exact_quote']
    if q in trans:
        gt['verified'] = True
        verified_count += 1
    else:
        gt['verified'] = False

print(f"Ground Truth 팩트 총 {len(ground_truth_id861)}개 중 자막 원문 일치 검증 완료: {verified_count}개")

with open('tests/results/id861_ground_truth.json', 'w', encoding='utf-8') as f:
    json.dump(ground_truth_id861, f, ensure_ascii=False, indent=2)

print("저장 완료: tests/results/id861_ground_truth.json")
conn.close()
