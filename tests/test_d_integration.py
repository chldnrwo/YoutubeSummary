# -*- coding: utf-8 -*-
"""
test_d_integration.py
=============================================================================
D안 로직 및 인터페이스 모킹 단위 테스트 스위트 (고속 검증용)
- 외부 API 호출 없음 (Mock)
- DB 접근 일체 없음 (운영 DB 100% 보호)
- 플래그 독립 분기, 에러 방어, C2 정규화 로직 검증
=============================================================================
"""

import sys
import os

os.environ["TESTING"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import unittest
from unittest.mock import patch, MagicMock

import insight_pipeline_d
from insight_pipeline_d import (
    ENABLE_MANUAL_D_PIPELINE,
    ENABLE_AUTO_D_PIPELINE,
    DPipelineExecutionError,
    _normalize_and_deduplicate_c2
)
import app


class TestDPipelineMockUnit(unittest.TestCase):

    def test_01_feature_flags_phase1_settings(self):
        """1. 1차 배포 설정 검증 (수동 선택 True, 15,000자 자동 전환 False 유지)"""
        self.assertTrue(ENABLE_MANUAL_D_PIPELINE, "1차 배포에서 ENABLE_MANUAL_D_PIPELINE은 True여야 합니다.")
        self.assertFalse(ENABLE_AUTO_D_PIPELINE, "1차 배포에서 ENABLE_AUTO_D_PIPELINE은 False여야 합니다.")
        print("✅ [단위 1 통과] 1차 배포 플래그 설정(수동 True, 자동 False) 정상 확인")

    @patch('app._call_gemini')
    def test_02_default_runs_a_plan_without_d(self, mock_call_gemini):
        """2. 수동 플래그가 꺼져 있을 때 use_d_pipeline=True를 전달해도 A안 실행 검증"""
        mock_call_gemini.return_value = (
            '{"title": "기존 A안 제목", "category": "경제", "analysis": "기존 A안 분석 내용"}',
            "gemini-3.1-flash-lite"
        )
        
        with patch('insight_pipeline_d.ENABLE_MANUAL_D_PIPELINE', False):
            title, cat, analysis, model_name = app.analyze_with_gemini(
                transcript="테스트 자막 " * 500,
                api_key="dummy_api_key",
                force_model="gemini-3.1-flash-lite",
                use_d_pipeline=True
            )
            
            self.assertEqual(title, "기존 A안 제목")
            self.assertEqual(cat, "경제")
            self.assertEqual(analysis, "기존 A안 분석 내용")
            mock_call_gemini.assert_called_once()
        print("✅ [단위 2 통과] ENABLE_MANUAL_D_PIPELINE=False 시 수동 요청에도 A안 안전 처리 확인")
        self.assertEqual(cat, "경제")
        self.assertEqual(analysis, "기존 A안 분석 내용")
        mock_call_gemini.assert_called_once()
        print("✅ [단위 2 통과] ENABLE_MANUAL_D_PIPELINE=False 시 수동 요청에도 A안 안전 처리 확인")

    def test_03_independent_flag_control(self):
        """3. 수동 선택과 15,000자 자동 전환 플래그의 상호 독립성 검증"""
        # 케이스 A: 수동 선택만 켜진 경우 (수동 요청 시 D안, 15,000자 자동 요청은 A안)
        with patch('insight_pipeline_d.ENABLE_MANUAL_D_PIPELINE', True):
            with patch('insight_pipeline_d.ENABLE_AUTO_D_PIPELINE', False):
                with patch('insight_pipeline_d.run_d_pipeline') as mock_d:
                    with patch('app._call_gemini') as mock_a:
                        mock_d.return_value = ("D제목", "경제", "D내용", "D모델")
                        mock_a.return_value = ('{"title": "A", "category": "경제", "analysis": "A"}', "A모델")
                        
                        # 1) use_d_pipeline=True -> D안 실행
                        app.analyze_with_gemini("짧은 자막", "key", use_d_pipeline=True)
                        mock_d.assert_called_once()
                        
                        # 2) 20,000자 자막이지만 use_d_pipeline=False -> 자동 전환 꺼져있으므로 A안 실행
                        app.analyze_with_gemini("가" * 20000, "key", use_d_pipeline=False)
                        mock_a.assert_called_once()

        # 케이스 B: 자동 전환만 켜진 경우 (수동 요청은 A안, 15,000자는 D안)
        with patch('insight_pipeline_d.ENABLE_MANUAL_D_PIPELINE', False):
            with patch('insight_pipeline_d.ENABLE_AUTO_D_PIPELINE', True):
                with patch('insight_pipeline_d.run_d_pipeline') as mock_d:
                    with patch('app._call_gemini') as mock_a:
                        mock_d.return_value = ("D제목", "경제", "D내용", "D모델")
                        mock_a.return_value = ('{"title": "A", "category": "경제", "analysis": "A"}', "A모델")
                        
                        # 1) use_d_pipeline=True여도 수동 플래그 꺼져있으면 A안 실행
                        app.analyze_with_gemini("짧은 자막", "key", use_d_pipeline=True)
                        mock_a.assert_called_once()
                        
                        # 2) 20,000자 자막은 자동 D안 실행
                        app.analyze_with_gemini("가" * 20000, "key", use_d_pipeline=False)
                        mock_d.assert_called_once()

        print("✅ [단위 3 통과] 수동 플래그와 자동 전환 플래그의 상호 독립 제어 완벽 확인")

    @patch('app._call_gemini')
    @patch('insight_pipeline_d.run_d_pipeline')
    def test_04_fallback_to_a_plan_on_error(self, mock_run_d, mock_call_gemini):
        """4. D안 실행 중 API 장애 발생 시 안전하게 기존 A안으로 Fallback되는지 검증"""
        mock_run_d.side_effect = DPipelineExecutionError("API 호출 실패 (429 Quota Exceeded)")
        mock_call_gemini.return_value = (
            '{"title": "Fallback A안 제목", "category": "경제", "analysis": "A안 안전 복귀 내용"}',
            "gemini-3.1-flash-lite"
        )
        
        with patch('insight_pipeline_d.ENABLE_MANUAL_D_PIPELINE', True):
            title, cat, analysis, model_name = app.analyze_with_gemini(
                transcript="긴급 테스트 자막",
                api_key="dummy_key",
                use_d_pipeline=True
            )
            self.assertEqual(title, "Fallback A안 제목")
            self.assertEqual(analysis, "A안 안전 복귀 내용")
            mock_call_gemini.assert_called_once()
        print("✅ [단위 4 통과] D안 장애 시 기존 A안 무손실 Fallback 안전망 검증 완료")

    def test_05_c2_deduplication_and_conflict_defense(self):
        """5. ID 1718 GT08 수치 혼동 방어: 5중 복합키 기반 지표 분리 검증"""
        raw_c1_extractions = [
            {
                "quantitative_data": [
                    {
                        "entity_or_subject": "AI 시장 및 인프라",
                        "metric_name": "시가총액",
                        "value": "600조 중반 -> 700조 돌파",
                        "context": "AI 및 반도체 인프라 시총 급증"
                    },
                    {
                        "entity_or_subject": "국내 반도체 업계",
                        "metric_name": "연간 영업이익",
                        "value": "올해 600조 중반, 내년 950조",
                        "context": "반도체 2개사 중심 영업이익"
                    }
                ],
                "claims": []
            }
        ]
        merged = _normalize_and_deduplicate_c2(raw_c1_extractions)
        metrics = merged.get("quantitative_data", [])
        self.assertEqual(len(metrics), 2, "동일한 '600조' 수치라도 주체와 지표가 다르면 각각 보존되어야 합니다.")
        print("✅ [단위 5 통과] 유사 수치(600조) 간 기업/지표 분리 및 혼동 방어 로직 검증 완료")


if __name__ == "__main__":
    print("\n" + "=" * 65)
    print("🧪 D안 기능 플래그 및 로직 단위 테스트 (고속 격리 검증)")
    print("=" * 65)
    unittest.main(verbosity=2)
