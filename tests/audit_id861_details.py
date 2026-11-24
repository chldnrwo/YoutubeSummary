# -*- coding: utf-8 -*-
import sqlite3
import re

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()
cursor.execute("SELECT transcript FROM insights WHERE id = 861")
trans = cursor.fetchone()[0]

print("=== 1. CAPEX 8.9~9% 문맥 확인 ===")
pos = trans.find("8.9%")
if pos == -1: pos = trans.find("8.9")
if pos != -1:
    print(trans[max(0, pos-250):min(len(trans), pos+250)].strip())
else:
    print("8.9% 못 찾음")

print("\n=== 2. 마이크론 200빌리언 / 2000억 달러 문맥 확인 ===")
matches = [m.start() for m in re.finditer(r'200\s*(?:빌리언|억|조)', trans)]
for p in matches:
    print(trans[max(0, p-200):min(len(trans), p+250)].strip())
    print("-" * 40)

print("\n=== 3. 10년물 4.48% 및 기술주 역설 문맥 확인 ===")
pos = trans.find("4.48")
if pos != -1:
    print(trans[max(0, pos-200):min(len(trans), pos+300)].strip())

print("\n=== 4. 가동률 99% 및 EPS 50% 문맥 확인 ===")
pos_99 = trans.find("99%")
if pos_99 == -1: pos_99 = trans.find("99")
print(f"99% 위치: {pos_99}")
if pos_99 != -1:
    print(trans[max(0, pos_99-100):min(len(trans), pos_99+150)].strip())

pos_50 = trans.find("50%")
print(f"50% 위치: {pos_50}")
if pos_50 != -1:
    print(trans[max(0, pos_50-100):min(len(trans), pos_50+150)].strip())

conn.close()
