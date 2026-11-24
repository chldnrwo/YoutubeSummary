# -*- coding: utf-8 -*-
import sqlite3
import re

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()

# 1. 백찬규 관련 영상 조회
cursor.execute("SELECT id, title, channel_title, length(transcript), transcript FROM insights WHERE transcript LIKE '%백찬규%' OR title LIKE '%백찬규%'")
rows = cursor.fetchall()
print(f"백찬규 일치 영상 수: {len(rows)}")
for r in rows:
    vid, title, ch, tlen, trans = r
    print(f"\nID {vid}: [{ch}] {title} ({tlen:,}자)")
    pos = 0
    while True:
        idx = trans.find('백찬규', pos)
        if idx == -1:
            break
        start = max(0, idx - 60)
        end = min(len(trans), idx + 100)
        print(f"  [문맥]: {trans[start:end].strip()}")
        pos = idx + 10

# 2. 사용자가 초기에 언급했던 4번 요청 프롬프트의 내용 확인:
# "팔로알토 매출 39%, EPS 13% 성장", "2027년 자금 조달 전망 약 1조 달러", "CAPEX 축소 예상 응답 52%", "반도체 롱 포지션 39%", "10년물 국채 5.07%"
# 이 키워드가 들어간 영상을 DB에서 찾아보자!
print("\n=== 초기 비교 영상(팔로알토, CAPEX 52%, 10년물 5.07%) 검색 ===")
query_keywords = ['팔로알토', 'CAPEX', '5.07%', '자금 조달', '1조 달러']
for kw in query_keywords:
    cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE transcript LIKE ?", (f'%{kw}%',))
    matched = cursor.fetchall()
    print(f"키워드 '{kw}' 일치 영상 수: {len(matched)}")
    for m in matched[:3]:
        print(f"  ID {m[0]}: [{m[2]}] {m[1]} ({m[3]:,}자)")

# 복합 검색: 팔로알토 AND 10년물
cursor.execute("SELECT id, title, channel_title, length(transcript), transcript FROM insights WHERE transcript LIKE '%팔로알토%' AND transcript LIKE '%10년물%'")
matched_target = cursor.fetchall()
print(f"\n[팔로알토 AND 10년물] 동시 일치 영상: {len(matched_target)}건")
for m in matched_target:
    print(f"  ID {m[0]}: [{m[2]}] {m[1]} ({m[3]:,}자)")

conn.close()
