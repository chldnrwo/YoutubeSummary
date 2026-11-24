# -*- coding: utf-8 -*-
import sqlite3
import re

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()
cursor.execute("SELECT transcript FROM insights WHERE id = 861")
trans = cursor.fetchone()[0]

print("=== ID 861 자막 내 키워드 탐색 ===")
keywords = ["펀드매니저", "설문", "조사", "응답", "포지션", "조달", "사이버보안", "롱", "숏", "BofA", "뱅크"]
for kw in keywords:
    matches = list(re.finditer(kw, trans))
    print(f"'{kw}' 출현 횟수: {len(matches)}")
    for m in matches[:2]:
        p = m.start()
        print(f"   문맥: {trans[max(0, p-40):min(len(trans), p+80)].strip()}")

# 혹시 다른 ID에 이 내용이 정확히 있는지 확인하기 위해 '52%'가 들어간 장문 경제 영상 검색
cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE transcript LIKE '%52%%' AND length(transcript) > 30000")
rows = cursor.fetchall()
print("\n=== 52% 포함 30,000자 이상 장문 영상 ===")
for r in rows:
    print(r)

conn.close()
