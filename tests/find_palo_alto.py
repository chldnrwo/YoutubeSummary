# -*- coding: utf-8 -*-
import sqlite3

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()

cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE transcript LIKE '%팔로알토%'")
rows = cursor.fetchall()
print("=== 팔로알토 포함 영상 ===")
for r in rows:
    print(r)

print("\n=== 팔로알토 자막 발언 문맥 ===")
for r in rows:
    cursor.execute("SELECT transcript FROM insights WHERE id = ?", (r[0],))
    t = cursor.fetchone()[0]
    pos = 0
    while True:
        idx = t.find('팔로알토', pos)
        if idx == -1: break
        print(f"[ID {r[0]}]: {t[max(0, idx-40):min(len(t), idx+100)].strip()}")
        pos = idx + 10

conn.close()
