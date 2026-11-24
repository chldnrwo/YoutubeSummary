# -*- coding: utf-8 -*-
import sqlite3

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()

# 1. '52%' 검색
cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE transcript LIKE '%52%%'")
print("=== 52% 포함 영상 ===")
for r in cursor.fetchall():
    print(r)

# 2. '39%' AND '팔로알토'
cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE transcript LIKE '%39%%' AND transcript LIKE '%팔로알토%'")
print("\n=== 39% AND 팔로알토 포함 영상 ===")
for r in cursor.fetchall():
    print(r)

# 3. '39%' AND '반도체'
cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE transcript LIKE '%39%%' AND transcript LIKE '%반도체%'")
print("\n=== 39% AND 반도체 포함 영상 ===")
for r in cursor.fetchall()[:5]:
    print(r)

# 4. '5.07%'
cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE transcript LIKE '%5.07%%'")
print("\n=== 5.07% 포함 영상 ===")
for r in cursor.fetchall():
    print(r)

# 5. 백찬규 센터장 영상(1718)에 52%나 39%가 있는지
cursor.execute("SELECT id, title, channel_title, length(transcript) FROM insights WHERE id = 1718 AND (transcript LIKE '%52%%' OR transcript LIKE '%39%%')")
print("\n=== ID 1718에 52% 또는 39% 포함 여부 ===")
for r in cursor.fetchall():
    print(r)

conn.close()
