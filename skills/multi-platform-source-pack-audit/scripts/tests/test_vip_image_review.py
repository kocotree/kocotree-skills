"""唯品会图片内容专项，验证实际台账输入、证据和完整审核接入。"""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validate_audit_completion as completion


def photo(path, sha=None):
    return {
        "relative_path": path,
        "sha256": sha or path,
        "is_image": "true",
        "open_status": "ok",
        "module": path.split("/")[0],
    }


class VipReviewTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            photo("主图/750/1.jpg"),
            photo("主图/800/1.jpg"),
            photo("详情页切片/2.jpg"),
            photo("详情/3.jpg"),
            photo("详情页/4.jpg"),
            photo("SKU/黑.jpg"),
        ]

    def review(
        self, name="运动卫衣", tags=("正面", "正面", "模特上身", "侧面", "细节")
    ):
        import vip_image_review as vip

        data = vip.template(self.rows, "KQ12345", name)
        data.update(
            basis="核对商品名和主图，黑、白两色",
            colors=["黑", "白"],
            lining="no",
            fleece="no",
        )
        for entry, tag in zip(data["images"].values(), tags):
            entry.update(status="checked", types=[tag], note="画面中部" + tag)
        return data

    def check(self, data):
        from vip_image_review import evaluate

        return evaluate(self.rows, data, "KQ12345")

    def test_delivery_gate_requires_vip_for_vip_or_unfiltered_scan_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for platforms in ([], ["唯品会", "京东自营"]):
                with self.assertRaises(ValueError):
                    completion.check_vip(self.rows, folder, "KQ12345", platforms)
            self.assertIsNone(
                completion.check_vip(self.rows, folder, "KQ12345", ["京东自营"])
            )

    def test_four_types_not_four_files_or_sku(self):
        data = self.review()
        self.assertEqual(5, len(data["images"]))
        self.assertEqual("达标", self.check(data)["coverage"])
        data["images"]["详情页/4.jpg"]["types"] = ["正面"]
        result = self.check(data)
        self.assertEqual(3, len(result["found"]))
        self.assertEqual("不足", result["coverage"])
        self.assertIn("背面", result["missing"])
        data["images"]["SKU/黑.jpg"] = data["images"]["详情页/4.jpg"]
        with self.assertRaises(ValueError):
            self.check(data)

    def test_four_types_do_not_hide_missing_shoe_sole_or_bag_interior(self):
        for name, category, last, missing in [
            ("户外运动鞋", "鞋", "鞋跟/鞋背", "鞋底"),
            ("小方壳双肩包", "包", "背面", "内里"),
        ]:
            data = self.review(name, ["正面", "正面", "平铺", last, "细节"])
            result = self.check(data)
            self.assertEqual(category, data["category"])
            self.assertEqual("达标", result["coverage"])
            self.assertEqual([missing], result["key_gaps"])
            self.assertIn(missing, result["missing"])

    def test_shared_detail_may_prove_lining_and_fleece_but_not_another_color(self):
        data = self.review("加绒夹克")
        data.update(lining="yes", fleece="yes")
        evidence = data["images"]["详情/3.jpg"]
        evidence.update(
            surface="里绒",
            types=["内里"],
            lining=["黑"],
            fleece=["黑"],
            note="黑色里绒局部",
        )
        result = self.check(data)
        self.assertEqual("达标", result["coverage"])
        self.assertEqual({"内里": ["白"], "里绒": ["白"]}, result["color_gaps"])
        self.assertIn("详情/3.jpg", result["by_color"]["里绒"]["黑"])
        evidence["fleece"] = ["蓝"]
        with self.assertRaises(ValueError):
            self.check(data)

    def test_pending_and_changed_inputs_block_delivery(self):
        data = self.review()
        item = data["images"]["详情/3.jpg"]
        for bad in (
            {"status": "pending"},
            {"types": ["鞋底"]},
            {"note": ""},
            {"sha256": "stale"},
        ):
            broken = copy.deepcopy(data)
            broken["images"]["详情/3.jpg"].update(bad)
            with self.assertRaises(ValueError):
                self.check(broken)
        item.update(status="needs_review", types=[], note="被遮挡，侧面存疑")
        result = self.check(data)
        self.assertEqual("待复核", result["coverage"])
        self.assertIn("详情/3.jpg", result["uncertain"])
        data["code"] = "KQ00000"
        with self.assertRaises(ValueError):
            self.check(data)

    def test_unknown_colors_and_special_categories_never_silently_pass(self):
        data = self.review("防风外套")
        data.update(lining="yes", colors=[])
        self.assertTrue(self.check(data)["pending"])

    def test_hat_and_hooded_coat_follow_apparel_rules(self):
        for name in ("户外帽", "连帽羽绒服"):
            data = self.review(name)
            result = self.check(data)
            self.assertEqual("达标", result["coverage"])
            self.assertFalse(result["special"])
            self.assertEqual(["背面", "平铺"], result["missing"])
            self.assertEqual("低风险" if name == "户外帽" else "中风险", result["risk"])
            self.assertEqual(
                ["正面", "模特上身"],
                self.check(self.review(name, ["细节"] * 5))["key_gaps"],
            )

    def test_outerwear_cannot_skip_color_checks(self):
        for name in (
            "小风息户外马甲",
            "儿童冲锋衣",
            "云朵暖暖棉服",
            "夹克",
            "羽绒服",
            "大衣",
            "外套",
        ):
            data = self.review(name)
            data["lining"] = "unknown"
            data["images"]["详情/3.jpg"].update(
                surface="里层", types=["内里"], lining=["黑"]
            )
            result = self.check(data)
            self.assertEqual(["白"], result["color_gaps"]["内里"])
            self.assertEqual("中风险", result["risk"])
            self.assertEqual("达标", result["coverage"])
            self.assertEqual(3, len(result["missing"]))

    def test_outer_material_and_filling_do_not_count_as_lining(self):
        for surface in ("外层", "填充物", "未确认", ""):
            data = self.review("棉服")
            image = data["images"]["详情/3.jpg"]
            image.update(surface=surface, types=["内里"], lining=["黑"])
            with self.assertRaises(ValueError):
                self.check(data)
            image.update(types=["细节"], lining=[])
            self.assertNotIn("内里", self.check(data)["found"])

    def test_sock_and_underwear_have_their_own_rules(self):
        socks = self.review("运动袜", ["侧面", "侧面", "细节", "细节", "平铺"])
        self.assertEqual("达标", self.check(socks)["coverage"])
        socks["images"]["详情页/4.jpg"]["types"] = []
        self.assertEqual("中风险", self.check(socks)["risk"])
        for name, key in (("内衣", "内里"), ("文胸", "内里"), ("内裤", "内里裆部")):
            data = self.review(name, ["正面", "正面", "背面", "平铺", "细节"])
            self.assertEqual([key], self.check(data)["key_gaps"])
            self.assertEqual("中风险", self.check(data)["risk"])

    def test_missing_threshold_and_key_gap_are_independent(self):
        for tags, risk in [
            (["正面", "模特上身"], "中风险"),
            (["正面", "模特上身", "平铺"], "低风险"),
            (["正面", "平铺", "侧面", "细节"], "中风险"),
        ]:
            data = self.review(tags=(tags * 3)[:5])
            self.assertEqual(risk, self.check(data)["risk"])

    def test_legacy_numeric_folders_require_visual_confirmation(self):
        from vip_image_review import template

        rows = [
            photo("750/1.jpg"),
            photo("800/1.jpg"),
            photo("更新主图/1.jpg"),
            photo("场景图/750/1.jpg"),
            photo("详情/images/2.jpg"),
        ]
        data = template(rows, "KQ12345", "户外帽")
        self.assertEqual("服饰", data["category"])
        self.assertEqual(
            {"750/1.jpg", "800/1.jpg", "更新主图/1.jpg", "详情/images/2.jpg"},
            set(data["images"]),
        )
        self.assertEqual("pending", data["images"]["750/1.jpg"]["status"])

    def test_stale_and_uncertain_records_never_create_positive_evidence(self):
        data = self.review()
        data["images"]["详情/3.jpg"]["status"] = "needs_review"
        with self.assertRaises(ValueError):
            self.check(data)
        del data["images"]["详情/3.jpg"]
        with self.assertRaises(ValueError):
            self.check(data)

    def test_no_images_is_an_explicit_gap(self):
        self.rows = [photo("SKU/黑.jpg")]
        result = self.check(self.review())
        self.assertEqual("待复核", result["coverage"])
        self.assertTrue(result["pending"])

    def test_conflicting_labels_on_the_same_bytes_cannot_inflate_coverage(self):
        self.rows[1]["sha256"] = self.rows[0]["sha256"]
        data = self.review()
        self.assertEqual(4, len(self.check(data)["found"]))
        data["images"]["主图/800/1.jpg"]["types"] = ["背面"]
        with self.assertRaises(ValueError):
            self.check(data)

    def test_negative_flags_for_fleece_coat_raise_review_notice(self):
        data = self.review("加绒大衣")
        self.assertEqual(2, len(self.check(data)["pending"]))

    def test_omitting_a_known_sku_color_blocks_final_review(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            data = self.review("防风夹克")
            data.update(colors=["白"], lining="yes")
            (folder / "vip-review.json").write_text(json.dumps(data), encoding="utf-8")
            sku = [{"颜色规格": "黑120", "尺寸（例子110/52）": "120/56"}]
            with self.assertRaises(ValueError):
                completion.check_vip(self.rows, folder, "KQ12345", ["唯品会"], sku)
            data.update(colors=["白", "黑"])
            (folder / "vip-review.json").write_text(json.dumps(data), encoding="utf-8")
            result = completion.check_vip(self.rows, folder, "KQ12345", ["唯品会"], sku)
            self.assertEqual({"内里": ["白", "黑"]}, result["color_gaps"])

    def test_doubtful_angle_does_not_hide_color_gap_in_report(self):
        from vip_image_review import markdown

        data = self.review("儿童马甲")
        data.update(lining="yes")
        data["images"]["详情/3.jpg"].update(
            status="needs_review", types=[], note="侧面不清"
        )
        result = self.check(data)
        self.assertEqual("中风险", result["risk"])
        report = markdown(result, data)
        self.assertIn("黑", report)
        self.assertIn("侧面不清", report)
        self.assertIn("补图", report)

    def test_fleece_requires_visible_pile(self):
        data = self.review("加绒裤")
        data.update(fleece="yes")
        data["images"]["详情/3.jpg"].update(surface="里层", fleece=["白"])
        with self.assertRaises(ValueError):
            self.check(data)
