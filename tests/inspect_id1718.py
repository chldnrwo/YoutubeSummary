# -*- coding: utf-8 -*-
import sqlite3
import re

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()
cursor.execute("SELECT id, title, channel_title, length(transcript), transcript, analysis_result FROM insights WHERE id = 1718")
vid, title, ch, tlen, trans, a_res = cursor.fetchone()

print(f"=== ID {vid}: [{ch}] {title} (자막 {tlen:,}자) ===")
print("기존 분석 결과(A안) 길이:", len(a_res) if a_res else 0)

# 주요 수치 및 인물/기관 언급 추출
num_matches = re.findall(r'(\d+[\d,\.]*\s*(?:%|원|달러|포인트|엔|조|억|만|배|개월|년|bp))', trans)
print(f"자막 내 출현 숫자 단위 개수: {len(num_matches)}개")

# 백찬규 센터장 발언 중심 주요 키워드 검색
keywords = ["백찬규", "NH", "미국", "한국", "금리", "환율", "삼성전자", "하이닉스", "엔비디아", "AI", "밸류에이션", "PBR", "PER", "코스피", "S&P", "나스닥", "CAPEX", "차트", "기술적"]
for kw in keywords:
    cnt = len(re.findall(kw, trans))
    if cnt > 0:
        print(f"• [{kw}]: {cnt}회")

# 주요 수치 포함 문장 선별
print("\n--- 주요 수치 포함 문장 샘플 (Ground Truth 구성용) ---")
metric_sentences = []
for p in re.finditer(r'([^.?!]*(?:\d+[\d,\.]*\s*(?:%|달러|조|억|포인트|배))[^.?!]*[.?!])', trans):
    sent = p.group(1).strip()
    if len(sent) > 20 and sent not in metric_sentences:
        metric_sentences.append(sent)

for s in metric_sentences[:12]:
    print(f"  - {s[:110]}...")

conn.close()
