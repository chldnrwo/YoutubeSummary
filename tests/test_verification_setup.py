# -*- coding: utf-8 -*-
import sys
import os
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 1. pipeline_a_plus 모듈 테스트
from tests.pipeline_a_plus import A_PLUS_SYSTEM_PROMPT, run_a_plus_pipeline

# 2. pipeline_improved_d 모듈 테스트
from tests.pipeline_improved_d import (
    cluster_c2_facts_dynamically,
    D3_REFINED_SECTION_PROMPT,
    D5_REFINED_SYNTHESIS_PROMPT
)

class TestVerificationSetup(unittest.TestCase):
    def test_a_plus_prompt_principles(self):
        """A+안 프롬프트가 7대 정보 보존 원칙을 충실히 포함하는지 검증"""
        self.assertIn("고밀도 지식 보존 엔진", A_PLUS_SYSTEM_PROMPT)
        self.assertIn("수치·시점·궤적의 100% 보존", A_PLUS_SYSTEM_PROMPT)
        self.assertIn("판단 변경 조건(Trigger)", A_PLUS_SYSTEM_PROMPT)
        self.assertIn("역사적 비교 사례", A_PLUS_SYSTEM_PROMPT)
        self.assertIn("의견과 객관적 사실의 엄격한 분리", A_PLUS_SYSTEM_PROMPT)
        self.assertNotIn("최고 권위의 리서치 헤드", A_PLUS_SYSTEM_PROMPT)

    def test_improved_d_dynamic_clustering(self):
        """D안 개선 클러스터링이 인덱스 슬라이싱 없이 동적으로 주제를 나누는지 검증"""
        sample_c2 = {
            "quantitative_data": [
                {"metric_name": "CAPEX 비율", "value": "8.9~9%", "entity_or_subject": "엔비디아", "context": "AI 설비투자"},
                {"metric_name": "국채 금리", "value": "4.48%", "entity_or_subject": "미국 10년물 국채", "context": "할인율 역설"},
                {"metric_name": "목표주가", "value": "320달러", "entity_or_subject": "BofA", "context": "엔비디아 목표가 상향"}
            ],
            "entities": [
                {"name": "엔비디아", "category": "기업"},
                {"name": "구글 TPU", "category": "기술"},
                {"name": "시타델 켄 그리핀", "category": "인물"}
            ],
            "arguments_and_causality": [
                {"topic": "AI 인프라 및 반도체 밸류체인", "claim": "HBM 증설 집중으로 낸드 공급 제한", "cause_and_effect": "설비투자 편중"},
                {"topic": "거시 유동성 및 헤지펀드 동향", "claim": "헤지펀드의 연말 매도 가능성", "cause_and_effect": "차익실현"}
            ],
            "investment_strategies_and_triggers": [
                {"strategy": "연준 유동성 공급 확인 후 진입", "trigger": "레포 금리 급등 또는 정책 전환"}
            ],
            "paradigm_shifts_and_conceptual_frameworks": [
                {"name": "비트 단위에서 토큰 단위 경제로 전환"}
            ]
        }

        clusters = cluster_c2_facts_dynamically(sample_c2)
        
        # 1) 최소 2개 이상의 독립 클러스터 생성 확인
        self.assertGreaterEqual(len(clusters), 2)
        
        # 2) '심층 분석 테마 N' 같은 일반 명칭이 아닌 구체적 제목 확인
        for c in clusters:
            self.assertFalse(c["title"].startswith("심층 분석 테마"))
            print(f"[검증 통과] 생성된 주제 {c['topic_index']}: '{c['title']}'")
        
        # 3) 엔터티와 전략이 누락 없이 주입되었는지 확인
        all_cluster_entities = [e["name"] for c in clusters for e in c["entities"]]
        self.assertIn("구글 TPU", all_cluster_entities)
        self.assertIn("시타델 켄 그리핀", all_cluster_entities)
        
        all_cluster_strats = [s["strategy"] for c in clusters for s in c["investment_strategies_and_triggers"]]
        self.assertIn("연준 유동성 공급 확인 후 진입", all_cluster_strats)
        
        # 4) 프레임워크가 전체 복제되지 않고 1회 배분되었는지 확인
        framework_count = sum(len(c["paradigm_frameworks"]) for c in clusters)
        self.assertEqual(framework_count, 1)

if __name__ == "__main__":
    unittest.main()
