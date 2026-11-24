# -*- coding: utf-8 -*-
"""
ID 861 영상 원문 자막 정밀 검증 스크립트
1. 초기 누락 키워드(CAPEX 52%, 반도체 롱 39%, HBM, 팔로알토, 1조 달러, 10년물 5.07% 등) 존재 여부 확인
2. ID 1718, ID 1701의 기본 정보 및 길이 확인
"""

import sqlite3
import re

conn = sqlite3.connect('insights.db')
cursor = conn.cursor()

# ID 861 조회
cursor.execute("SELECT id, title, channel_title, length(transcript), transcript FROM insights WHERE id = 861")
row_861 = cursor.fetchone()

if not row_861:
    print("ID 861 영상을 찾을 수 없습니다.")
else:
    vid, title, ch, tlen, trans = row_861
    print(f"=== ID 861 영상 정보 ===")
    print(f"ID: {vid}")
    print(f"채널: [{ch}]")
    print(f"제목: {title}")
    print(f"자막 길이: {tlen:,}자\n")

    # 핵심 키워드 검색
    target_patterns = [
        ("CAPEX 52%", [r"CAPEX", r"케펙스", r"설비투자", r"52%"]),
        ("반도체 롱 포지션 39%", [r"롱.*39", r"39%.*롱", r"포지션.*39", r"39%"]),
        ("팔로알토", [r"팔로알토", r"Palo Alto"]),
        ("1조 달러", [r"1조", r"1조\s*달러"]),
        ("10년물 국채 5.07%", [r"10년물", r"5\.07", r"5\.07%"]),
        ("EPS 13%", [r"EPS.*13", r"13%.*EPS", r"13%"]),
        ("매출 39%", [r"매출.*39", r"39%.*매출"]),
        ("HBM 관련", [r"HBM", r"HBM3", r"HBM3E", r"HBM4"]),
        ("BofA / 뱅크오브아메리카", [r"BofA", r"뱅크오브아메리카", r"뱅크\s*오브\s*아메리카"])
    ]

    print("--- [핵심 키워드 원문 검색 결과] ---")
    for label, regexes in target_patterns:
        matched = False
        sample_text = ""
        for rg in regexes:
            matches = list(re.finditer(rg, trans, re.IGNORECASE))
            if matches:
                matched = True
                pos = matches[0].start()
                start = max(0, pos - 50)
                end = min(len(trans), pos + 100)
                sample_text = trans[start:end].strip()
                break
        status = "✅ 존재함" if matched else "❌ 없음"
        print(f"[{status}] {label}")
        if matched:
            print(f"      └ 문맥: {sample_text}")

# ID 1718 및 ID 1701 확인
print("\n=== 후속 테스트 영상 확인 ===")
for target_id in [1718, 1701]:
    cursor.execute("SELECT id, title, channel_title, category, length(transcript) FROM insights WHERE id = ?", (target_id,))
    r = cursor.fetchone()
    if r:
        print(f"ID {r[0]}: [{r[3]}] [{r[2]}] {r[1]} ({r[4]:,}자)")

conn.close()
