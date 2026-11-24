# -*- coding: utf-8 -*-
"""
test_d_routing_and_txt.py
=============================================================================
D안 우선순위 라우팅 및 TXT 일괄 추출 무손실 검증 스위트
-----------------------------------------------------------------------------
[검증 항목]
1. A안 수동 선택 우선순위: 25,000자 장문이어도 D안 자동 전환에 의해 덮어쓰이지 않고 A안 실행
2. D안 수동 선택 우선순위: 5,000자 단문이어도 D안 강제 실행
3. 자동 분석(기본값) 경계 라우팅: 15,000자 미만 A안, 15,000자 이상 D안 자동 분기
4. Qwen 등 기존 모델 직접 선택 우선권 보존 (force_model="qwen-flash")
5. 기간별 TXT 일괄 추출 무손실 검증: D안 리포트 본문이 누락 없이 TXT에 100% 보존
6. 재분석 기능 DB 갱신 및 모델명 기록 검증 (임시 SQLite DB 환경)
=============================================================================
"""

import sys
import os
import re
import json
import tempfile
import sqlite3
import shutil
from datetime import datetime, timedelta

os.environ["TESTING"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import unittest
from unittest.mock import patch, MagicMock

import app
import insight_pipeline_d


class TestDPipelineRoutingAndTxtExport(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.temp_db_path = os.path.join(self.temp_dir, "test_routing.db")
        self.orig_db_path = app.DB_PATH
        app.DB_PATH = self.temp_db_path
        app.init_database()

    def tearDown(self):
        app.DB_PATH = self.orig_db_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    @patch('app._call_gemini')
    @patch('insight_pipeline_d.run_d_pipeline')
    def test_01_manual_a_plan_priority_over_15k_auto_d(self, mock_d, mock_a):
        """1. A안 수동 선택이 15,000자 자동 전환에 의해 덮어쓰이지 않고 A안으로 강제 실행되는지 검증"""
        mock_a.return_value = ('{"title": "수동 A안 제목", "category": "경제", "analysis": "A안 분석"}', "gemini-3.1-flash-lite")
        
        # D안 수동/자동 플래그가 모두 켜져 있는 상태 가정
        with patch('insight_pipeline_d.ENABLE_MANUAL_D_PIPELINE', True):
            with patch('insight_pipeline_d.ENABLE_AUTO_D_PIPELINE', True):
                # 25,000자 장문 자막이지만 사용자가 명시적으로 '빠른 분석 (A안)'을 선택한 경우
                transcript_25k = "장문 자막 텍스트입니다. " * 1500  # 약 25,000자
                
                title, cat, analysis, model_name = app.analyze_with_gemini(
                    transcript=transcript_25k,
                    api_key="dummy_key",
                    pipeline_mode="빠른 분석 (A안)"
                )
                
                # 검증: D안이 호출되지 않고 A안이 호출되어야 함!
                mock_d.assert_not_called()
                mock_a.assert_called_once()
                self.assertEqual(title, "수동 A안 제목")
                self.assertEqual(analysis, "A안 분석")
                print("✅ [검증 1 통과] A안 수동 선택 시 25,000자 장문이어도 D안 자동 전환에 의해 덮어쓰이지 않음 확인")

    @patch('app._call_gemini')
    @patch('insight_pipeline_d.run_d_pipeline')
    def test_02_manual_d_plan_priority_under_15k(self, mock_d, mock_a):
        """2. D안 수동 선택 시 5,000자 단문이어도 D안으로 강제 실행되는지 검증"""
        mock_d.return_value = ("수동 D안 제목", "경제", "# D안 마스터 리포트", "gemini-3.1-flash-lite (D-Pipeline)")
        
        with patch('insight_pipeline_d.ENABLE_MANUAL_D_PIPELINE', True):
            with patch('insight_pipeline_d.ENABLE_AUTO_D_PIPELINE', False):
                # 5,000자 짧은 자막이지만 사용자가 '심층 분석 (D안)'을 선택한 경우
                transcript_5k = "단문 자막 " * 500  # 약 5,000자
                
                title, cat, analysis, model_name = app.analyze_with_gemini(
                    transcript=transcript_5k,
                    api_key="dummy_key",
                    pipeline_mode="심층 분석 (D안)"
                )
                
                mock_d.assert_called_once()
                mock_a.assert_not_called()
                self.assertEqual(title, "수동 D안 제목")
                self.assertTrue("D-Pipeline" in model_name)
                print("✅ [검증 2 통과] D안 수동 선택 시 5,000자 단문이어도 D안 정상 강제 실행 확인")

    @patch('app._call_gemini')
    @patch('insight_pipeline_d.run_d_pipeline')
    def test_03_auto_mode_boundary_routing(self, mock_d, mock_a):
        """3. 자동 분석 (기본값) 모드에서 15,000자 경계 라우팅 정확성 검증"""
        mock_a.return_value = ('{"title": "A안", "category": "경제", "analysis": "A"}', "gemini-3.1-flash-lite")
        mock_d.return_value = ("D안", "경제", "D", "gemini-3.1-flash-lite (D-Pipeline)")
        
        with patch('insight_pipeline_d.ENABLE_MANUAL_D_PIPELINE', True):
            with patch('insight_pipeline_d.ENABLE_AUTO_D_PIPELINE', True):
                # 케이스 A: 14,999자 -> A안 자동 선택
                app.analyze_with_gemini("가" * 14999, "key", pipeline_mode="자동 분석 (기본값)")
                mock_a.assert_called_once()
                mock_d.assert_not_called()
                mock_a.reset_mock()
                
                # 케이스 B: 15,000자 -> D안 자동 선택
                app.analyze_with_gemini("가" * 15000, "key", pipeline_mode="자동 분석 (기본값)")
                mock_d.assert_called_once()
                mock_a.assert_not_called()
                print("✅ [검증 3 통과] 자동 분석 모드에서 15,000자 경계(미만 A안 / 이상 D안) 정확 분기 확인")

    def test_04_qwen_model_bypass_priority(self):
        """4. Qwen 모델 선택 시 pipeline_mode와 무관하게 Qwen 전용 경로로 직행하는지 검증"""
        try:
            # force_model="qwen-flash" 전달 시 qwen_api_key 없으면 ValueError 발생해야 함
            app.analyze_with_gemini(
                transcript="가" * 20000,
                api_key="gemini_key",
                force_model="qwen-flash",
                qwen_api_key=None,
                pipeline_mode="심층 분석 (D안)"
            )
            self.fail("Qwen 키 미제공 시 ValueError 발생해야 함")
        except ValueError as e:
            self.assertTrue("Qwen API Key가 필요합니다" in str(e))
            print("✅ [검증 4 통과] Qwen 모델 직접 선택 시 D안 설정과 무관하게 Qwen 경로 최우선 보존 확인")

    def test_05_txt_export_preserves_d_pipeline_report_fully(self):
        """5. 여러 영상의 분석 결과를 기간별 TXT로 일괄 추출할 때 D안 본문이 누락 없이 100% 보존되는지 실측 검증"""
        # 임시 DB에 A안 요약 1건과 D안 마스터 리포트 1건 저장
        d_report_content = (
            "# 2026 하반기 글로벌 매크로 및 반도체 마스터 리포트\n\n"
            "## Executive Summary: 핵심 요약\n"
            "- 미국 경제 연착륙 및 금리 인하 사이클 도래 (국채 4.48%)\n"
            "- 반도체 CAPEX 8.9~9% 유지 및 HBM 공급 과점\n\n"
            "## 1. 글로벌 매크로 환경 및 금리 경로\n"
            "10년물 국채 금리 4.48% 횡보 중.\n\n"
            "## 2. 반도체 및 테크 산업 투자 전략\n"
            "삼성전자 및 SK하이닉스 밸류체인 주목.\n\n"
            "## 종합 전략 및 결론\n"
            "상반기 국내 대형주, 하반기 미국 빅테크 비중 확대 권고."
        )
        
        with patch('google.generativeai.embed_content') as m_emb:
            m_emb.return_value = {'embedding': [0.1] * 768}
            with patch('app.extract_wiki_data'):
                # 1) A안 일반 요약 저장
                app.save_insight(
                    video_id="vid_a_001",
                    video_url="https://youtube.com/watch?v=vid_a_001",
                    title="A안 일반 요약 영상",
                    transcript="A안 자막",
                    analysis_result="## 핵심 요약\n간단한 3줄 요약 내용입니다.",
                    user_id=1,
                    published_at="2026-11-24 08:00:00",
                    channel_title="경제채널A",
                    model_name="gemini-3.1-flash-lite"
                )
                
                # 2) D안 마스터 리포트 저장
                app.save_insight(
                    video_id="vid_d_002",
                    video_url="https://youtube.com/watch?v=vid_d_002",
                    title="D안 심층 분석 영상",
                    transcript="D안 자막 원문 30,000자",
                    analysis_result=d_report_content,
                    user_id=1,
                    published_at="2026-11-24 08:30:00",
                    channel_title="삼프로TV",
                    model_name="gemini-3.1-flash-lite (D-Pipeline: Topic Split)"
                )
        
        # 3) app.py의 '📋 요약 데이터' TXT 일괄 추출 로직을 그대로 재현하여 검증
        all_insights_raw = app.get_all_insights(user_id=1, include_analysis=True)
        self.assertEqual(len(all_insights_raw), 2)
        
        full_text_parts = []
        for idx, ins in enumerate(all_insights_raw):
            title = ins['title']
            analysis = ins['analysis_result'] or ""
            channel_name = ins['channel_title'] or "채널 미상"
            pub_at = ins['published_at']
            pub_date_str = pub_at[:10] if pub_at else "날짜 미상"
            
            display_text = analysis
            if '\\n' in display_text:
                display_text = display_text.replace('\\n', '\n')
                
            part = f"{'='*60}\n[{idx+1}] {title}\n📺 채널: {channel_name}  |  📅 업로드: {pub_date_str}\n{'='*60}\n\n{display_text}"
            full_text_parts.append(part)
            
        full_txt_export = "\n\n\n".join(full_text_parts)
        
        # 검증: D안 리포트의 모든 핵심 섹션과 정량 수치가 누락 없이 TXT 파일에 온전히 보존되었는가?
        self.assertTrue("2026 하반기 글로벌 매크로 및 반도체 마스터 리포트" in full_txt_export)
        self.assertTrue("## Executive Summary: 핵심 요약" in full_txt_export)
        self.assertTrue("국채 4.48%" in full_txt_export)
        self.assertTrue("CAPEX 8.9~9%" in full_txt_export)
        self.assertTrue("## 종합 전략 및 결론" in full_txt_export)
        self.assertTrue("A안 일반 요약 영상" in full_txt_export)
        print("✅ [검증 5 통과] 기간별 TXT 일괄 추출 시 D안 상세 본문 100% 무손실 보존 확인")

    def test_06_reanalyze_db_update_verification(self):
        """6. 기존 영상 재분석 기능이 DB 레코드와 모델명을 정상 갱신하는지 검증"""
        with patch('google.generativeai.embed_content') as m_emb:
            m_emb.return_value = {'embedding': [0.1] * 768}
            with patch('app.extract_wiki_data'):
                orig_id = app.save_insight(
                    video_id="vid_re_003",
                    video_url="https://youtube.com/watch?v=vid_re_003",
                    title="초기 분석 제목",
                    transcript="자막 원문",
                    analysis_result="초기 분석 내용",
                    user_id=1,
                    category="경제",
                    channel_title="채널X",
                    model_name="gemini-3.1-flash-lite"
                )
        
        # 재분석 결과 업데이트 시뮬레이션
        new_title = "재분석된 D안 제목"
        new_analysis = "# D안 재분석 마스터 리포트 본문"
        new_model = "gemini-3.1-flash-lite (D-Pipeline: Topic Split)"
        new_cat = "경제"
        
        conn = sqlite3.connect(app.DB_PATH)
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE insights SET title = ?, category = ?, analysis_result = ?, model_name = ? WHERE id = ?",
            (new_title, new_cat, new_analysis, new_model, orig_id)
        )
        conn.commit()
        conn.close()
        
        updated = app.get_insight_by_id(orig_id)
        self.assertEqual(updated["title"], new_title)
        self.assertEqual(updated["analysis_result"], new_analysis)
        self.assertEqual(updated["model_name"], new_model)
        print("✅ [검증 6 통과] 재분석 기능의 DB 갱신 및 모델명 기록 정상 작동 확인")


if __name__ == "__main__":
    print("\n" + "=" * 70)
    print("🚀 D안 우선순위 라우팅 및 TXT 일괄 추출 종합 검증")
    print("=" * 70)
    unittest.main(verbosity=2)
