import copy
import csv
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from automation.core import InvalidInput, holding_changes, merge_progress, parse_holdings, parse_ocr, public_holdings
from automation.pipeline import build_public, candidate, commit_pending, recover
from automation import run
from automation.heartbeat import update as heartbeat
from automation.prepare_repo import prepare
from datetime import date

ROOT = Path(__file__).resolve().parents[1]
SEED = {"version": 1, "target": 50000, "records": [{"day": 424, "date": None, "amount": 41434}]}


def csv_bytes(market="US", positions=None, summary=False):
    if positions is None:
        positions = [("AAA", "Example A", "10", "100"), ("BBB", "Example B", "20", "200")]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["代號", "股票名稱", "目前庫存", "現值", "幣別", "市場", "庫存成本", "投資損益", "報酬率"] if market == "US" else ["股票名稱", "股數", "現值", "幣別", "交易別", "付出成本", "預估損益", "報酬率"])
    for symbol, name, qty, value in positions:
        writer.writerow([symbol, name, qty, value, "美元", "美國", "PRIVATE_COST_CANARY", "12.34", "6.78%"] if market == "US" else [name, qty, value, "台幣", "現股", "PRIVATE_COST_CANARY", "-23", "-1.25%"])
    if summary:
        writer.writerow(["總預估現值", str(sum(float(p[3]) for p in positions))])
        writer.writerow(["總融資金額", "0"])
    return out.getvalue().encode("utf-8-sig")


def ocr_observations(day=424, amount=41434, percent="82.9", target=50000):
    entries = [("距離離職日還有", .2, .1), ("2月", .25, .3), ("20日", .25, .5),
               (f"每月${target:,}", .49, .1), ("月初提領報酬", .55, .05), (f"${amount:,}", .62, .6),
               (f"達成進度{percent}%", .68, .65), (f"${amount:,}", .76, .8),
               (f"第{day}天", .79, .7), (f"目標${target:,}", .77, .1)]
    return [{"text": t, "confidence": .5, "x": x, "y": y, "width": .1, "height": .03} for t, y, x in entries]


def sources(day="2026-12-23"):
    return {"TW": {"raw": csv_bytes("TW", summary=True), "asOf": "2026-12-22", "id": "private-tw-file"},
            "US": {"raw": csv_bytes(), "asOf": "2026-12-22", "id": "private-us-file"},
            "screenshot": {"raw": b"synthetic image", "asOf": day, "id": "private-image-file"}}


def first_candidate():
    return candidate(None, sources(), parse_ocr(ocr_observations()), SEED)


class HoldingsTests(unittest.TestCase):
    def test_actual_broker_summary_short_rows_and_thousands(self):
        data = parse_holdings(csv_bytes("TW", [("", "測試基金", "1,182", "2,556")], summary=False), "TW", "2026-12-22")
        self.assertEqual(data["positions"][0]["quantity"], "1182")
        self.assertEqual(len(parse_holdings(csv_bytes("TW", summary=True), "TW", "2026-12-22")["positions"]), 2)

    def test_fractional_shares_and_class_b_symbols(self):
        result = parse_holdings(csv_bytes(positions=[("BRK/B", "Class B", "0.123456", "123")]), "US", "2026-12-22")
        self.assertEqual(result["positions"][0]["quantity"], "0.123456")
        self.assertEqual(result["positions"][0]["symbol"], "BRK/B")

    def test_cp950_and_quoted_stock_names(self):
        raw = csv_bytes("TW", [("", "測試,基金", "12", "22")]).decode("utf-8-sig").encode("cp950")
        self.assertEqual(parse_holdings(raw, "TW", "2026-12-22")["positions"][0]["name"], "測試,基金")

    def test_missing_fields_duplicate_positions_and_empty_export_are_rejected(self):
        for raw in (b"wrong,header\n1,2", csv_bytes(positions=[]), csv_bytes(positions=[("AAA", "A", "1", "10"), ("AAA", "A", "1", "10")])):
            with self.assertRaises(InvalidInput): parse_holdings(raw, "US", "2026-12-22")

    def test_empty_holdings_need_explicit_review(self):
        self.assertEqual(parse_holdings(csv_bytes(positions=[]), "US", "2026-12-22", allow_empty=True)["positions"], [])

    def test_truncated_row_cannot_trigger_liquidation(self):
        with self.assertRaises(InvalidInput): parse_holdings(b"\xef\xbb\xbf" + "代號,股票名稱,目前庫存,現值,幣別,市場\nAAA,A,10\n".encode(), "US", "2026-12-22")

    def test_summary_mismatch_and_margin_are_rejected(self):
        raw = csv_bytes("TW", summary=True).replace(b"300.0", b"9999.0")
        with self.assertRaises(InvalidInput): parse_holdings(raw, "TW", "2026-12-22")
        with self.assertRaises(InvalidInput): parse_holdings(csv_bytes("TW").decode("utf-8-sig").replace("現股", "融資").encode(), "TW", "2026-12-22")

    def test_only_owner_approved_holding_fields_are_serialized(self):
        public = public_holdings(parse_holdings(csv_bytes(), "US", "2026-12-22"))
        self.assertEqual(public["positions"][0]["weightPct"], 33.3)
        self.assertEqual(public["positions"][0]["quantity"], "10")
        self.assertEqual(public["positions"][0]["unrealizedPnl"], "12.34")
        self.assertEqual(public["positions"][0]["returnPct"], "6.78")
        content = json.dumps(public)
        for private in ("value", "庫存成本", "PRIVATE_COST_CANARY"):
            self.assertNotIn(private, content)


class HoldingMetricsTests(unittest.TestCase):
    def test_broker_fields_are_used_without_recalculating_performance(self):
        tw = public_holdings(parse_holdings(csv_bytes("TW"), "TW", "2026-12-22"))["positions"][0]
        self.assertEqual((tw["unrealizedPnl"], tw["returnPct"]), ("-23", "-1.25"))
        raw = csv_bytes(positions=[("AAA", "A", "0.00000012", "1")])
        us = public_holdings(parse_holdings(raw, "US", "2026-12-22"))["positions"][0]
        self.assertEqual(us["quantity"], "0.00000012")
        self.assertEqual(us["unrealizedPnl"], "12.34")

    def test_missing_metrics_stay_unknown_and_invalid_return_is_rejected(self):
        raw = csv_bytes().replace(b"12.34,6.78%", b"--,--")
        result = public_holdings(parse_holdings(raw, "US", "2026-12-22"))["positions"][0]
        self.assertIsNone(result["unrealizedPnl"])
        self.assertIsNone(result["returnPct"])
        with self.assertRaises(InvalidInput):
            parse_holdings(csv_bytes().replace(b"6.78%", b"6.78"), "US", "2026-12-22")

    def test_projection_upgrade_preserves_trade_batch_and_retirement_history(self):
        old = first_candidate()
        old.pop("holdingsProjectionVersion")
        for market in old["holdings"].values():
            for position in market["positions"]:
                position.pop("unrealizedPnl")
                position.pop("returnPct")
        old["public"]["changes"][0]["status"] = "compared"
        old["public"]["changes"][0]["events"] = [{"symbol": "AAA", "name": "A", "kind": "加碼"}]
        original = copy.deepcopy(old)
        upgraded = candidate(old, sources(), None, SEED)
        self.assertEqual(upgraded["public"]["records"], old["public"]["records"])
        self.assertEqual(upgraded["public"]["changes"], old["public"]["changes"])
        self.assertEqual(upgraded["public"]["countdown"], old["public"]["countdown"])
        self.assertEqual(upgraded["holdingsProjectionVersion"], 2)
        self.assertIsNone(candidate(upgraded, sources(), None, SEED))
        self.assertEqual(old, original)


class ChangeTests(unittest.TestCase):
    def snapshot(self, values, as_of="2026-12-22", market="US"):
        return parse_holdings(csv_bytes(market, values), market, as_of)

    def test_first_snapshot_has_no_fabricated_trades(self):
        self.assertEqual(holding_changes(None, self.snapshot([("AAA", "A", "10", "10")]))["events"], [])

    def test_all_four_changes_without_prices_or_quantities(self):
        previous = self.snapshot([("AAA", "A", "10", "10"), ("BBB", "B", "30", "30"), ("CCC", "C", "20", "20")])
        current = self.snapshot([("AAA", "A", "15", "15"), ("BBB", "B", "20", "20"), ("DDD", "D", "3", "3")], "2026-12-23")
        events = holding_changes(previous, current)["events"]
        self.assertEqual({r["symbol"]: r["kind"] for r in events}, {"AAA": "加碼", "BBB": "減碼", "CCC": "清倉", "DDD": "新建倉"})
        self.assertTrue(all(set(e) == {"symbol", "name", "kind"} for e in events))

    def test_price_only_change_is_not_a_trade(self):
        old = self.snapshot([("AAA", "A", "10", "100")])
        new = self.snapshot([("AAA", "A", "10", "120")])
        self.assertEqual(holding_changes(old, new)["events"], [])

    def test_split_like_change_is_quarantined(self):
        old = self.snapshot([("AAA", "A", "10", "100")])
        new = self.snapshot([("AAA", "A", "20", "100")])
        self.assertEqual(holding_changes(old, new)["events"][0]["kind"], "待確認異動")

    def test_tw_rename_ambiguity_is_not_presented_as_two_confirmed_trades(self):
        old = self.snapshot([("", "舊名稱", "10", "100")], market="TW")
        new = self.snapshot([("", "新名稱", "10", "100")], market="TW")
        self.assertEqual({r["kind"] for r in holding_changes(old, new)["events"]}, {"待確認異動"})

    def test_market_and_date_order_must_match(self):
        old = self.snapshot([("AAA", "A", "10", "100")])
        new = self.snapshot([("AAA", "A", "10", "100")], "2026-12-21")
        with self.assertRaises(InvalidInput): holding_changes(old, new)


class OCRTests(unittest.TestCase):
    def test_redundant_fields_and_countdown_are_extracted(self):
        result = parse_ocr(ocr_observations())
        self.assertEqual((result["day"], result["amount"], result["target"], result["percentage"]), (424, 41434, 50000, 82.9))
        self.assertEqual(result["countdown"], {"months": 2, "days": 20})

    def test_amount_percentage_conflict_fails_closed(self):
        with self.assertRaises(InvalidInput): parse_ocr(ocr_observations(percent="89.9"))

    def test_disagreeing_repeated_amount_and_low_confidence_are_rejected(self):
        rows = ocr_observations()
        rows[7]["text"] = "$41,484"
        with self.assertRaises(InvalidInput): parse_ocr(rows)
        rows = ocr_observations()
        rows[8]["confidence"] = .1
        with self.assertRaises(InvalidInput): parse_ocr(rows)

    def test_missing_duplicate_target_or_changed_layout_is_rejected(self):
        with self.assertRaises(InvalidInput): parse_ocr(ocr_observations()[:-1])
        with self.assertRaises(InvalidInput): parse_ocr([])

    def test_graph_target_ocr_aliases_still_require_matching_amount(self):
        self.assertEqual(run.corroborate_graph_target("目 樣 $50,000", "$50,000", 50000), 50000)
        self.assertEqual(run.corroborate_graph_target("目標 550,000", "$50,000", 50000), 50000)
        self.assertEqual(run.corroborate_graph_target("日標$50,000", "50,000", 50000), 50000)
        with self.assertRaisesRegex(InvalidInput, "OCR_TARGET_NOT_CORROBORATED"):
            run.corroborate_graph_target("目標$40,000", "$40,000", 50000)
        with self.assertRaisesRegex(InvalidInput, "OCR_TARGET_NOT_CORROBORATED"):
            run.corroborate_graph_target("$50,000", "$50,000", 50000)
        with self.assertRaisesRegex(InvalidInput, "OCR_TARGET_NOT_CORROBORATED"):
            run.corroborate_graph_target("目標", "", 50000)

    def test_decline_and_more_than_100_percent_are_preserved(self):
        history = merge_progress(SEED["records"], parse_ocr(ocr_observations()), "2026-12-23", 50000)
        history = merge_progress(history, parse_ocr(ocr_observations(425, 40000, "80.0")), "2026-12-24", 50000)
        history = merge_progress(history, parse_ocr(ocr_observations(427, 52000, "104.0")), "2026-12-26", 50000)
        self.assertEqual([r["amount"] for r in history], [41434, 40000, 52000])
        self.assertEqual([r["day"] for r in history], [424, 425, 427])

    def test_existing_day_target_and_elapsed_date_conflicts_are_rejected(self):
        history = merge_progress(SEED["records"], parse_ocr(ocr_observations()), "2026-12-23", 50000)
        with self.assertRaises(InvalidInput): merge_progress(history, parse_ocr(ocr_observations(amount=40000, percent="80.0")), "2026-12-23", 50000)
        with self.assertRaises(InvalidInput): merge_progress(history, parse_ocr(ocr_observations(day=425)), "2026-12-26", 50000)
        with self.assertRaises(InvalidInput): merge_progress(history, parse_ocr(ocr_observations(target=100000, percent="41.4")), "2026-12-23", 50000)


def linux_ocr_available():
    if not sys.platform.startswith("linux") or not shutil.which("tesseract"):
        return False
    try:
        from PIL import Image, ImageFont
        ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 24, index=3)
        return True
    except Exception:
        return False


def render_progress_screenshot(graph_text="目標$50,000", graph_size=18, graph_fill=(18, 18, 18), include_graph_target=True, dark_chart=False, image_format="PNG", quality=95):
    from PIL import Image, ImageDraw, ImageFont
    width, height = 1170, 1950
    image = Image.new("RGB", (width, height), (18, 18, 18))
    draw = ImageDraw.Draw(image)
    regular = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    bold = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"

    def font(size, heavy=False):
        return ImageFont.truetype(bold if heavy else regular, size, index=3)

    def draw_centered(box, text, fill, size, heavy=False):
        x0, y0, x1, y1 = box[0] * width, box[1] * height, box[2] * width, box[3] * height
        face = font(size, heavy)
        bbox = draw.textbbox((0, 0), text, font=face)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((x0 + max(0, (x1 - x0 - tw) / 2), y0 + max(0, (y1 - y0 - th) / 2) - bbox[1]), text, font=face, fill=fill)

    draw_centered((.22, .17, .78, .225), "致親愛的自己，距離離職日還有", (255, 255, 255), 34)
    draw_centered((.17, .23, .83, .34), "2    20", (255, 255, 255), 96, True)
    draw_centered((.045, .485, .16, .54), "每月", (255, 255, 255), 34)
    draw_centered((.165, .485, .43, .54), "$50,000", (230, 190, 70), 36, True)
    draw_centered((.025, .55, .35, .59), "月初提領報酬", (255, 255, 255), 28)
    draw_centered((.605, .60, .95, .677), "41,434", (255, 255, 255), 64, True)
    draw_centered((.625, .68, .97, .72), "達成進度 82.9%", (236, 196, 78), 34, True)
    if include_graph_target:
        if dark_chart:
            draw.rectangle([int(.12 * width), int(.758 * height), int(.35 * width), int(.792 * height)], fill=(22, 20, 28))
            draw.line([(int(.12 * width), int(.775 * height)), (int(.35 * width), int(.775 * height))], fill=(190, 190, 190), width=1)
            draw_centered((.132, .763, .337, .787), graph_text, graph_fill if graph_fill != (18, 18, 18) else (220, 220, 220), graph_size)
        else:
            draw.rectangle([int(.12 * width), int(.758 * height), int(.35 * width), int(.792 * height)], fill=(232, 232, 226))
            draw_centered((.132, .763, .337, .787), graph_text, graph_fill, graph_size)
    draw_centered((.78, .755, .94, .788), "$41,434", (255, 255, 255), 26)
    draw_centered((.78, .785, .94, .815), "第424天", (230, 230, 230), 24)
    output = io.BytesIO()
    image.save(output, format=image_format, quality=quality)
    return output.getvalue()


@unittest.skipUnless(linux_ocr_available(), "Linux Tesseract OCR with CJK fonts is required")
class LinuxOCRTests(unittest.TestCase):
    def test_chart_target_is_corroborated_from_independent_ocr(self):
        result = run.ocr(render_progress_screenshot())
        self.assertEqual((result["day"], result["amount"], result["target"], result["percentage"]), (424, 41434, 50000, 82.9))
        self.assertEqual(result["countdown"], {"months": 2, "days": 20})

    def test_gray_chart_target_is_still_read_without_relaxing_the_guard(self):
        result = run.ocr(render_progress_screenshot(graph_size=24, graph_fill=(90, 90, 90)))
        self.assertEqual(result["target"], 50000)

    def test_mismatched_or_missing_chart_target_is_rejected(self):
        with self.assertRaisesRegex(InvalidInput, "OCR_TARGET_NOT_CORROBORATED"):
            run.ocr(render_progress_screenshot(graph_text="目標$40,000"))
        with self.assertRaisesRegex(InvalidInput, "OCR_TARGET_NOT_CORROBORATED"):
            run.ocr(render_progress_screenshot(include_graph_target=False))

    def test_dark_chart_target_line_is_corroborated_without_relaxing_the_guard(self):
        result = run.ocr(render_progress_screenshot(dark_chart=True))
        self.assertEqual(result["target"], 50000)
        jpeg = run.ocr(render_progress_screenshot(dark_chart=True, image_format="JPEG", quality=95))
        self.assertEqual(jpeg["target"], 50000)
        with self.assertRaisesRegex(InvalidInput, "OCR_TARGET_NOT_CORROBORATED"):
            run.ocr(render_progress_screenshot(dark_chart=True, graph_text="目標$40,000"))


class PipelineTests(unittest.TestCase):
    def test_no_new_data_skips_ocr_and_deployment(self):
        first = first_candidate()
        self.assertIsNone(candidate(first, sources(), None, SEED))

    def test_failed_ocr_does_not_advance_private_baseline(self):
        first = first_candidate()
        original = copy.deepcopy(first)
        new_sources = sources("2026-12-24")
        new_sources["screenshot"]["raw"] = b"new image"
        new_sources["US"]["raw"] = csv_bytes(positions=[("AAA", "A", "15", "150")])
        with self.assertRaises(InvalidInput): candidate(first, new_sources, None, SEED)
        self.assertEqual(first, original)

    def test_changes_replace_the_prior_batch_instead_of_accumulating(self):
        active = first_candidate()
        latest = sources()
        latest["US"]["raw"] = csv_bytes(positions=[("AAA", "Example A", "15", "150"), ("BBB", "Example B", "20", "200")])
        second = candidate(active, latest, None, SEED)
        self.assertEqual(second["public"]["changes"][0]["events"][0]["kind"], "加碼")
        latest["US"]["raw"] = csv_bytes(positions=[("AAA", "Example A", "15", "180"), ("BBB", "Example B", "20", "210")])
        third = candidate(second, latest, None, SEED)
        self.assertEqual(third["public"]["changes"][0]["events"], [])

    def test_failed_publication_keeps_active_state_and_retry_compares_last_success(self):
        active = first_candidate()
        pending = copy.deepcopy(active)
        pending["releaseId"] = "not-published"
        state = {"version": 1, "active": active, "pending": pending}
        self.assertEqual(recover(state, active["releaseId"])["active"], active)
        with self.assertRaises(InvalidInput): commit_pending(state, active["releaseId"])

    def test_publication_success_checkpoint_failure_recovers_without_duplicate(self):
        active = first_candidate()
        pending = copy.deepcopy(active)
        pending["releaseId"] = "success"
        state = {"version": 1, "active": active, "pending": pending}
        recovered = recover(state, "success")
        self.assertEqual(recovered["active"], pending)
        self.assertIsNone(recovered["pending"])
        self.assertIsNone(candidate(recovered["active"], sources(), None, SEED))

    def test_missing_private_state_does_not_rebaseline_existing_public_site(self):
        with self.assertRaises(InvalidInput): recover(None, "existing-live-release")

    def test_public_build_excludes_all_raw_and_private_inputs(self):
        public = first_candidate()["public"]
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "dist"
            build_public(ROOT, output, public)
            files = {str(p.relative_to(output)) for p in output.rglob("*") if p.is_file()}
            self.assertEqual(files, {"index.html", "styles.css", "app.js", "data.mjs", ".nojekyll", "data/live.json", "data/records.json"})
            combined = "\n".join(p.read_text() for p in output.rglob("*") if p.is_file())
            for private in ("PRIVATE_COST_CANARY", "private-tw-file", '"value"', "original-record.png"):
                self.assertNotIn(private, combined)

    def test_public_extra_field_is_rejected(self):
        public = first_candidate()["public"]
        public["holdings"][0]["positions"][0]["cost"] = "SECRET"
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(InvalidInput): build_public(ROOT, Path(temp) / "dist", public)

    def test_cloud_is_disabled_without_explicit_approval(self):
        with patch.dict("os.environ", {"PUBLICATION_APPROVED": "false"}):
            with self.assertRaisesRegex(InvalidInput, "PUBLICATION_NOT_APPROVED"): run.cloud_client()

    def test_invalid_latest_csv_never_writes_checkpoint(self):
        class FakeDrive:
            writes = []
            def load_state(self): return None
            def list_inputs(self, *args):
                rows = sources()
                rows["US"]["raw"] = b"corrupt csv"
                return rows
            def save_state(self, state): self.writes.append(state)
        drive = FakeDrive()
        with tempfile.TemporaryDirectory() as temp, patch.object(run, "cloud_client", return_value=({"public_site_url": "https://example.github.io/site", "drive_folder_id": "folder", "selectors": {}}, drive)), patch.object(run, "get_live_release", return_value=None), patch.object(run, "ocr", return_value=parse_ocr(ocr_observations())):
            with self.assertRaises(InvalidInput): run.stage_cloud(Path(temp) / "dist")
        self.assertEqual(drive.writes, [])

    def test_schedule_is_fixed_and_publication_is_explicitly_gated(self):
        workflow = (ROOT / ".github/workflows/daily-update.yml").read_text()
        active_lines = "\n".join(line for line in workflow.splitlines() if not line.lstrip().startswith("#"))
        if "schedule:" in active_lines:
            self.assertEqual(active_lines.count("cron:"), 1)
            self.assertIn("cron: '0 23 * * *'", active_lines)
        self.assertIn("PUBLICATION_APPROVED == 'true'", active_lines)
        self.assertIn("path: dist", active_lines)
        self.assertNotIn("path: .private", active_lines)
        self.assertIn("github.event.repository.private == false", active_lines)

    def test_heartbeat_contains_only_date_and_updates_at_most_every_28_days(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "heartbeat.json"
            self.assertTrue(heartbeat(path, date(2026, 12, 1)))
            self.assertFalse(heartbeat(path, date(2026, 12, 20)))
            self.assertTrue(heartbeat(path, date(2026, 12, 29)))
            self.assertEqual(json.loads(path.read_text()), {"lastChecked": "2026-12-29"})

    def test_source_preparation_excludes_raw_inputs_and_deprecated_artwork(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "source"
            prepare(path)
            self.assertFalse((path / ".private").exists())
            self.assertFalse((path / "assets").exists())
            self.assertFalse((path / "screenshot-outline.mjs").exists())
            self.assertFalse((path / "sites").exists())
            self.assertFalse((path / "data/live.json").exists())
            self.assertTrue((path / ".github/workflows/daily-update.yml").exists())


if __name__ == "__main__": unittest.main()
