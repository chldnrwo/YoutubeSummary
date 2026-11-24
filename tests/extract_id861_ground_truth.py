# -*- coding: utf-8 -*-
"""
ID 861 원문 자막 정밀 분석 및 독립 Ground Truth 후보군 추출 스크립트
"""

import sqlite3
import re

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()
cursor.execute("SELECT id, title, channel_title, length(transcript), transcript FROM insights WHERE id = 861")
vid, title, ch, tlen, trans = cursor.fetchone()

print(f"[{vid}] {title} (총 {tlen:,}자)")

# 숫자 + 단위 패턴 추출
num_patterns = re.findall(r'(\d+[\d,\.]*\s*(?:%|원|달러|포인트|엔|조|억|만|배|개월|년|bp))', trans)
print(f"자막 내 출현 숫자 단위 개수: {len(num_patterns)}개")

# 주요 기업/종목/인물 키워드
keywords = [
    "엔비디아", "삼성전자", "SK하이닉스", "마이크론", "팔로알토", "브로드컴", "TSMC",
    "HBM", "HBM3", "HBM3E", "낸드", "디램", "DDR5", "웨이퍼",
    "국채", "금리", "환율", "10년물", "유가", "AI", "토큰", "데이터센터", "클라우드"
]

print("\n--- 주요 키워드별 언급 횟수 및 대표 문장 ---")
for kw in keywords:
    matches = list(re.finditer(kw, trans, re.IGNORECASE))
    cnt = len(matches)
    if cnt > 0:
        pos = matches[0].start()
        sample = trans[max(0, pos-30):min(len(trans), pos+70)].strip()
        print(f"• [{kw}] ({cnt}회): {sample}")

# 주요 수치 발언 위치 추출 (달러, %, 조, 억 등)
print("\n--- 주요 수치 포함 발언 샘플 (Ground Truth 구성용) ---")
metric_sentences = []
for p in re.finditer(r'([^.?!]*(?:\d+[\d,\.]*\s*(?:%|달러|조|억|포인트|배))[^.?!]*[.?!])', trans):
    sent = p.group(1).strip()
    if any(k in sent for k in ["엔비디아", "하이닉스", "삼성", "마이크론", "HBM", "국채", "금리", "목표", "매출", "영업이익", "상향", "하락", "증설"]):
        if len(sent) > 20 and sent not in metric_sentences:
            metric_sentences.append(sent)

print(f"선별된 핵심 수치 문장 수: {len(metric_sentences)}개")
for s in metric_sentences[:15]:
    print(f"  - {s[:100]}...")

conn.close()
