"""Regression tests for calibrated sentiment scoring."""
import tempfile
import unittest
from unittest.mock import patch

from src.analyzer import LLMAnalyzer, RuleAnalyzer
from src.models import Post


LEI_JUN_POST = (
    "雷军现身新浪总部雷军给微博员工送伴手礼 中午的福利，终于赶上啦！感谢雷总，"
    "雨露均沾[666][666] - 新浪网。雷军现身新浪总部雷军给微博员工送伴手礼 "
    "中午的福利，终于赶上啦！感谢雷总，雨露均沾[666][666] 新浪网"
)


def make_post(content: str) -> Post:
    return Post(
        id="sentiment-test",
        platform="test",
        author="tester",
        content=content,
        timestamp="2026-12-02T13:00:00",
    )


class RuleAnalyzerRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.analyzer = RuleAnalyzer()

    def test_lei_jun_gift_post_is_positive_not_extremely_negative(self) -> None:
        result = self.analyzer.analyze_post(make_post(LEI_JUN_POST))

        self.assertGreater(result.sentiment, 0.25)
        self.assertGreater(result.intensity, 0)
        self.assertNotIn("雷", result.matched_keywords)

    def test_person_name_is_not_a_negative_cue(self) -> None:
        result = self.analyzer.analyze_post(make_post("雷军参加小米新车发布会"))

        self.assertGreaterEqual(result.sentiment, -0.05)
        self.assertNotIn("雷", result.matched_keywords)

    def test_explicit_compound_bao_lei_remains_negative(self) -> None:
        result = self.analyzer.analyze_post(make_post("公司暴雷，债务危机持续扩大"))

        self.assertLess(result.sentiment, -0.3)
        self.assertIn("暴雷", result.matched_keywords)

    def test_repeating_same_text_does_not_multiply_a_lexical_cue(self) -> None:
        once = self.analyzer.analyze_post(make_post("产品非常看好"))
        repeated = self.analyzer.analyze_post(make_post("产品非常看好 产品非常看好"))

        self.assertAlmostEqual(once.sentiment, repeated.sentiment, places=4)

    def test_signal_topic_words_alone_do_not_create_sentiment(self) -> None:
        result = self.analyzer.analyze_post(
            make_post("雷军出席会议，讨论政策、监管及公司上市安排")
        )

        self.assertAlmostEqual(result.sentiment, 0.0, places=4)

    def test_negated_praise_is_not_scored_as_positive(self) -> None:
        result = self.analyzer.analyze_post(make_post("这款产品不满意，暂时不推荐"))

        self.assertLess(result.sentiment, -0.2)

    def test_factual_sales_boom_is_positive(self) -> None:
        """无直接褒义词，但销量/锁单/售罄等事实型正面信号应判为正面。"""
        result = self.analyzer.analyze_post(make_post(
            "小米增程SUV双车降价上市、四分钟锁单破万辆 雷军：五周内即可交付"))

        self.assertGreater(result.sentiment, 0.25)
        self.assertTrue(any(k in result.matched_keywords
                            for k in ("锁单", "破万", "即可交付")))

    def test_factual_sold_out_is_positive(self) -> None:
        result = self.analyzer.analyze_post(make_post("新车上市即售罄，供不应求"))

        self.assertGreater(result.sentiment, 0.25)

    def test_factual_unsold_inventory_is_negative(self) -> None:
        """无直接贬义词，但滞销/库存积压等事实型负面信号应判为负面。"""
        result = self.analyzer.analyze_post(make_post(
            "某品牌新能源车滞销，库存积压严重"))

        self.assertLess(result.sentiment, -0.25)

    def test_product_recall_is_negative(self) -> None:
        result = self.analyzer.analyze_post(make_post("产品质量问题频发，宣布召回"))

        self.assertLess(result.sentiment, -0.25)

    def test_price_cut_alone_is_neutral(self) -> None:
        """「降价」本身不直接带情绪（可能是策略也可能是卖不动），保持中性。"""
        result = self.analyzer.analyze_post(make_post("小米宣布旗下车型降价"))

        self.assertAlmostEqual(result.sentiment, 0.0, places=2)

    def test_tech_product_launch_is_positive(self) -> None:
        """公司发布技术/产品代表创新进展，应判为温和正面（即使无直接褒义词）。"""
        result = self.analyzer.analyze_post(make_post(
            "小米发布Xiaomi-Robotics-U1具身多视角模型，机器人ETF午后回调"))

        self.assertGreater(result.sentiment, 0.25)

    def test_launch_with_poor_sales_is_negative(self) -> None:
        """发布新品但销量惨淡，负面情绪应主导，不能被「发布」的正面抵消。"""
        result = self.analyzer.analyze_post(make_post(
            "某品牌手机发布新品后销量惨淡"))

        self.assertLess(result.sentiment, -0.25)

    def test_negated_launch_is_not_positive(self) -> None:
        """「未发布」「没有推出」被否定时，不应给事件型正面分。"""
        result = self.analyzer.analyze_post(make_post(
            "小米迟迟未发布新款机器人，市场观望"))

        self.assertLessEqual(result.sentiment, 0.1)

    def test_verb_negative_is_caught(self) -> None:
        """「害了」「绑架」等动词型负面应被识别。"""
        result = self.analyzer.analyze_post(make_post(
            "恒大模式害了中国足球10几年"))

        self.assertLess(result.sentiment, -0.25)

    def test_financial_loss_is_strongly_negative(self) -> None:
        """「打水漂」「退市」等财务损失组合应判为强负面。"""
        result = self.analyzer.analyze_post(make_post(
            "474亿打水漂，恒大汽车要退市了"))

        self.assertLess(result.sentiment, -0.5)

    def test_legal_trouble_is_negative(self) -> None:
        """「被抓」等法律/监管类负面应被识别。"""
        result = self.analyzer.analyze_post(make_post(
            "许家印被抓，恒大完了"))

        self.assertLess(result.sentiment, -0.25)

    def test_debt_default_is_negative(self) -> None:
        """「逾期」「血本无归」等违约类负面应被识别。"""
        result = self.analyzer.analyze_post(make_post(
            "恒大理财产品逾期，投资者血本无归"))

        self.assertLess(result.sentiment, -0.25)

    def test_very_satisfied_is_not_negated(self) -> None:
        """「非常满意」中的「非」不应被误判为否定词。"""
        result = self.analyzer.analyze_post(make_post(
            "工程完工了，业主非常满意"))

        self.assertGreater(result.sentiment, 0.25)

    def test_achievement_headline_is_positive(self) -> None:
        """「拿下N个IPO」等成就型新闻标题应判为正面。"""
        result = self.analyzer.analyze_post(make_post(
            "雷军的投资战队，今年拿下11个IPO了"))

        self.assertGreater(result.sentiment, 0.25)

    def test_business_improvement_is_positive(self) -> None:
        """「改善」「稳健」等经营改善表述应判为正面。"""
        result = self.analyzer.analyze_post(make_post(
            "毛利率持续改善，现金流稳健"))

        self.assertGreater(result.sentiment, 0.25)

    def test_layoffs_and_shutdown_are_negative(self) -> None:
        """「裁员」「关停」等经营收缩应判为负面。"""
        result = self.analyzer.analyze_post(make_post(
            "公司大规模裁员，关停两家工厂"))

        self.assertLess(result.sentiment, -0.25)

    def test_broken_issue_price_is_negative(self) -> None:
        """「破发」「跌破发行价」等破位应判为负面。"""
        result = self.analyzer.analyze_post(make_post(
            "上市首日破发，跌破发行价"))

        self.assertLess(result.sentiment, -0.25)

    def test_supply_chain_rupture_is_negative(self) -> None:
        """「讨薪」「资金链断裂」等供应链风险应判为负面。"""
        result = self.analyzer.analyze_post(make_post(
            "供应商上门讨薪，资金链断裂"))

        self.assertLess(result.sentiment, -0.25)

    def test_forward_denial_flips_polarity(self) -> None:
        """情绪词后接「不实/纯属谣言」时，负面应被翻转为正面。"""
        result = self.analyzer.analyze_post(make_post(
            "裁员传闻不实，公司经营正常"))

        self.assertGreater(result.sentiment, 0)

    def test_good_news_exhausted_is_negative(self) -> None:
        """「利好出尽」里的「利好」应被抑制，整体判为负面。"""
        result = self.analyzer.analyze_post(make_post(
            "利好出尽，股价应声回落"))

        self.assertLess(result.sentiment, -0.25)

    def test_english_denial_flips_polarity(self) -> None:
        """英文辟谣表达（denied）应把前面的负面词翻转为正面，与中文一致。"""
        result = self.analyzer.analyze_post(make_post(
            "Layoffs denied by the company"))

        self.assertGreater(result.sentiment, 0)

    def test_ambiguous_english_words_are_not_scored(self) -> None:
        """与中文「安全/反弹」对齐，英文 safe/rebound 不再直接计为正面。"""
        result = self.analyzer.analyze_post(make_post(
            "The plan is safe and set to rebound"))

        self.assertAlmostEqual(result.sentiment, 0.0, places=2)

    def test_denial_across_clause_does_not_flip(self) -> None:
        """跨小句的「尚无证据」不应翻转前一小句的正向词。"""
        result = self.analyzer.analyze_post(make_post(
            "业绩大增，尚无证据表明造假"))

        self.assertGreater(result.sentiment, -0.3)


class LLMAnalyzerCalibrationTests(unittest.TestCase):
    def make_analyzer(self) -> LLMAnalyzer:
        self.cache_dir = tempfile.TemporaryDirectory()
        with patch("src.analyzer._CACHE_DIR", self.cache_dir.name):
            analyzer = LLMAnalyzer({"api_key": "test-key"})
        self.addCleanup(self.cache_dir.cleanup)
        return analyzer

    def test_low_confidence_extreme_score_falls_back_to_rule(self) -> None:
        analyzer = self.make_analyzer()
        post = make_post(LEI_JUN_POST)
        base_score = RuleAnalyzer().analyze_post(post).sentiment
        response = {
            "sentiment": -1.0,
            "intensity": 1.0,
            "confidence": 0.4,
            "evidence": ["雷"],
            "rationale": "只因文本出现雷字",
            "signals": [],
        }

        with patch.object(analyzer, "_llm_call", return_value=response):
            result = analyzer.analyze([post], entity="雷军")[0]

        self.assertEqual(result.sentiment, base_score)

    def test_supported_high_confidence_extreme_score_is_retained(self) -> None:
        analyzer = self.make_analyzer()
        post = make_post("小米质量问题严重，用户体验极差")
        response = {
            "sentiment": -0.95,
            "intensity": 0.95,
            "confidence": 0.98,
            "evidence": ["质量问题严重", "体验极差"],
            "rationale": "明确描述严重质量问题与负面体验",
            "signals": [],
        }

        with patch.object(analyzer, "_llm_call", return_value=response):
            result = analyzer.analyze([post], entity="小米")[0]

        self.assertEqual(result.sentiment, -0.95)

    def test_extreme_score_on_ordinary_thanks_falls_back(self) -> None:
        analyzer = self.make_analyzer()
        post = make_post(LEI_JUN_POST)
        base_score = RuleAnalyzer().analyze_post(post).sentiment
        response = {
            "sentiment": 1.0,
            "intensity": 1.0,
            "confidence": 1.0,
            "evidence": ["感谢雷总，雨露均沾"],
            "rationale": "表达了感谢",
            "signals": [],
        }

        with patch.object(analyzer, "_llm_call", return_value=response):
            result = analyzer.analyze([post], entity="雷军")[0]

        self.assertEqual(result.sentiment, base_score)

    def test_invalid_llm_response_falls_back_to_rule(self) -> None:
        analyzer = self.make_analyzer()
        post = make_post(LEI_JUN_POST)
        base_score = RuleAnalyzer().analyze_post(post).sentiment

        with patch.object(analyzer, "_llm_call", return_value={"sentiment": "not-a-number"}):
            result = analyzer.analyze([post], entity="雷军")[0]

        self.assertEqual(result.sentiment, base_score)


if __name__ == "__main__":
    unittest.main()
