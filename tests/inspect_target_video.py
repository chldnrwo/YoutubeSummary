import sqlite3
import json

conn = sqlite3.connect('insights.db')
conn.row_factory = sqlite3.Row
c = conn.cursor()

c.execute("""
    SELECT id, video_id, title, category, model_name, created_at, 
           length(transcript) as t_len, length(analysis_result) as a_len,
           analysis_result
    FROM insights 
    WHERE video_id = 'eWbLdwLtixU'
    ORDER BY id ASC
""")
rows = c.fetchall()
print(f"조회된 레코드 수: {len(rows)}")

for r in rows:
    print(f"\n[ID {r['id']}] 모델: {r['model_name']}, 생성일: {r['created_at']}")
    print(f"제목: {r['title']}")
    print(f"자막 길이: {r['t_len']}, 분석 결과 길이: {r['a_len']}")
    print("-" * 50)
    # 본문 앞부분 및 헤더 구조 출력
    lines = r['analysis_result'].splitlines()
    headers = [l for l in lines if l.startswith('#')]
    print("헤더 구조:")
    for h in headers[:15]:
        print("  ", h)

conn.close()
