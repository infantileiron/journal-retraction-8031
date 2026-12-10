import http.client
import json
import math
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

from app import handover
from app.access import Actor
from app.errors import Conflict
from app.http_api import create_server
from tests.support import CatalogCase

REPO_ROOT = Path(__file__).resolve().parents[1]
EDITOR = Actor("handover-editor", "editor")
DESK = Actor("handover-desk", "publisher")
READER = Actor("handover-reader", "viewer")

VIEW_TOKEN = "handover-viewer-token-000000000001"
EDIT_TOKEN = "handover-editor-token-000000000002"
PUBLISH_TOKEN = "handover-publisher-token-000000000003"


def percentile_95(values):
    """Nearest-rank 95th percentile, as a 40-sample harness would take."""
    ordered = sorted(values)
    rank = math.ceil(0.95 * len(ordered))
    return ordered[rank - 1]


def assert_sheet_internally_consistent(testcase, sheet):
    """Delta and dispatch opinion must derive from one registered snapshot."""
    previous, current = sheet["previous"], sheet["current"]
    exact_delta = (Fraction(current["adoptions"], current["lookups"])
                   - Fraction(previous["adoptions"], previous["lookups"]))
    testcase.assertEqual(
        Fraction(sheet["delta_numerator"], sheet["delta_denominator"]), exact_delta)
    testcase.assertEqual(sheet["delta_ratio"], handover.ratio_text(exact_delta))
    dispatch = sheet["dispatch"]
    testcase.assertEqual(dispatch["delta_ratio"], sheet["delta_ratio"])
    if dispatch["pending_count"]:
        testcase.assertEqual(dispatch["opinion"], handover.LABEL_WAIT_RECEIPT)
    elif exact_delta < 0:
        testcase.assertEqual(dispatch["opinion"], handover.LABEL_SEND_REVIEW)
    else:
        testcase.assertEqual(dispatch["opinion"], handover.LABEL_NO_REVIEW)


class HandoverRateTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.catalog.seed_handover_scenario()
        self.sheet = self.catalog.handover_sheet(EDITOR)

    def test_fixture_matches_the_brief_counts(self):
        by_code = {edition["code"]: edition for edition in self.sheet["editions"]}
        self.assertEqual((by_code["v1"]["lookups"], by_code["v1"]["adoptions"]), (2000, 1))
        self.assertEqual((by_code["v2"]["lookups"], by_code["v2"]["adoptions"]), (2001, 1))
        self.assertEqual(by_code["v1"]["rate_ratio"], "1/2000")
        self.assertEqual(by_code["v2"]["rate_ratio"], "1/2001")
        # 新版另有一份只登记打开出处的稿件，包含在 2001 之内
        self.assertEqual(by_code["v2"]["pending"], 1)
        self.assertEqual(self.sheet["dispatch"]["outstanding"][0]["manuscript_id"], "LK-V2-0002")

    def test_delta_is_exact_proportion_and_not_zero(self):
        expected = Fraction(1, 2001) - Fraction(1, 2000)
        self.assertEqual(expected, Fraction(-1, 4002000))
        self.assertEqual(
            Fraction(self.sheet["delta_numerator"], self.sheet["delta_denominator"]), expected)
        self.assertEqual(self.sheet["delta_ratio"], "-1/4002000")
        # 与纸本登记差距不超过十亿分之一
        paper_gap = -1 / 4002000
        self.assertLessEqual(abs(self.sheet["delta"] - paper_gap), 1e-9)
        self.assertLessEqual(self.sheet["paper_check"]["abs_gap"], 1e-9)
        self.assertTrue(self.sheet["paper_check"]["within_tolerance"])
        # 旧交班单把变化写成零；修复后不得再为零
        self.assertNotEqual(self.sheet["delta"], 0.0)
        self.assertNotEqual(self.sheet["delta_ratio"], "0/1")

    def test_direction_shows_fall_in_chinese(self):
        self.assertEqual(self.sheet["direction"], "down")
        self.assertEqual(self.sheet["trend"], "下降")
        self.assertEqual(self.sheet["direction_label"], "下降")
        self.assertTrue(self.sheet["falling"])
        self.assertFalse(self.sheet["rising"])
        self.assertIn("下降", self.sheet["headline"])
        self.assertIn("-1/4002000", self.sheet["headline"])
        # 派单意见旁仍写当时已登记的差值
        self.assertEqual(self.sheet["dispatch"]["delta_ratio"], "-1/4002000")
        self.assertAlmostEqual(self.sheet["dispatch"]["delta"], -1 / 4002000, delta=1e-9)

    def test_two_sources_in_one_lookup_count_as_one_adopted_manuscript(self):
        self.catalog.register_handover_lookups(DESK, {"editions": [
            {"code": "old", "label": "旧目录", "entries": [
                {"id": "O-ADOPT", "state": "adopted", "adopted_sources": 1},
                {"id": "O-DROP", "state": "abandoned"}]},
            {"code": "new", "label": "新目录", "entries": [
                # 同一次查阅采用两条出处：出处条数为 2，采用稿仍只计 1 份
                {"id": "N-TWO-SOURCES", "state": "adopted", "adopted_sources": 2, "sources": 2},
                {"id": "N-OPEN", "state": "opened"},
                {"id": "N-DROP", "state": "abandoned"}]},
        ]})
        sheet = self.catalog.handover_sheet(EDITOR, "old", "new")
        current = sheet["current"]
        self.assertEqual(current["lookups"], 3)
        self.assertEqual(current["adoptions"], 1)
        self.assertEqual(current["adopted_sources_total"], 2)
        expected_delta = Fraction(1, 3) - Fraction(1, 2)
        self.assertEqual(Fraction(sheet["delta_numerator"], sheet["delta_denominator"]),
                         expected_delta)
        assert_sheet_internally_consistent(self, sheet)

    def test_any_authenticated_role_can_read_and_register(self):
        sheet = self.catalog.handover_sheet(READER)
        self.assertEqual(sheet["delta_ratio"], "-1/4002000")
        # 交班单是编辑台共享单据：viewer 身份的经手人也可登记回执
        result = self.catalog.register_handover_receipt(
            READER, {"manuscript_id": "LK-V2-0002", "decision": "采用"})
        self.assertTrue(result["recorded"])
        self.assertEqual(self.catalog.handover_sheet(READER)["dispatch"]["opinion"], "免复核")


class DispatchFlowTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.catalog.seed_handover_scenario()
        self.pending_id = "LK-V2-0002"

    def sheet(self):
        return self.catalog.handover_sheet(EDITOR)

    def test_initial_opinion_is_waiting_for_receipt(self):
        sheet = self.sheet()
        dispatch = sheet["dispatch"]
        self.assertTrue(dispatch["all_receipts_settled"] is False)
        self.assertEqual(dispatch["pending_count"], 1)
        self.assertEqual(dispatch["opinion"], handover.LABEL_WAIT_RECEIPT)
        self.assertEqual(sheet["dispatch_opinion"], handover.LABEL_WAIT_RECEIPT)
        self.assertEqual(sheet["opinion"], handover.LABEL_WAIT_RECEIPT)
        self.assertEqual(dispatch["outstanding"][0]["state_label"], "等回执")
        # 尚未接件时席位空闲，但接件措辞常量已在单上
        self.assertFalse(dispatch["seat"]["occupied"])
        self.assertIsNone(dispatch["seat"]["intake"])
        self.assertEqual(dispatch["seat"]["intake_label"], "本班复核")

    def test_seat_intake_writes_this_shift_label_and_repeats_idempotently(self):
        first = self.catalog.record_handover_intake(
            DESK, {"manuscript_id": self.pending_id})
        self.assertTrue(first["recorded"])
        self.assertEqual(first["label"], "本班复核")
        self.assertEqual(first["intake"]["label"], "本班复核")
        self.assertEqual(first["intake"]["state"], "accepted")

        sheet = self.sheet()
        seat = sheet["dispatch"]["seat"]
        self.assertTrue(seat["occupied"])
        self.assertEqual(seat["intake"]["label"], "本班复核")
        self.assertEqual(seat["intake"]["lookup_id"], self.pending_id)

        again = self.catalog.record_handover_intake(
            DESK, {"manuscript_id": self.pending_id})
        self.assertFalse(again["recorded"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["intake"]["label"], "本班复核")

    def test_one_seat_rejects_a_second_active_intake_for_another_manuscript(self):
        self.catalog.record_handover_intake(DESK, {"manuscript_id": self.pending_id})
        self.catalog.register_handover_lookups(DESK, {
            "edition": "v2",
            "entries": [{"id": "LK-V2-EXTRA-OPEN", "state": "opened"}]})
        with self.assertRaises(Conflict):
            self.catalog.record_handover_intake(
                DESK, {"manuscript_id": "LK-V2-EXTRA-OPEN"})

    def test_abandon_receipt_keeps_rate_lower_and_orders_review(self):
        self.catalog.record_handover_intake(DESK, {"manuscript_id": self.pending_id})
        result = self.catalog.register_handover_receipt(DESK, {
            "receipt_id": "RC-FLOW-ABANDON",
            "manuscript_id": self.pending_id,
            "decision": "abandon"})
        self.assertTrue(result["recorded"])
        self.assertEqual(result["dispatch_opinion"], "送复核")

        sheet = self.sheet()
        by_code = {e["code"]: e for e in sheet["editions"]}
        self.assertEqual(by_code["v2"]["adoptions"], 1)
        self.assertEqual(by_code["v2"]["pending"], 0)
        self.assertEqual(sheet["delta_ratio"], "-1/4002000")
        self.assertEqual(sheet["trend"], "下降")
        self.assertEqual(sheet["dispatch"]["opinion"], "送复核")
        self.assertEqual(sheet["dispatch"]["final_opinion"], "送复核")
        # 送复核：席位仍被本班接件占用
        self.assertTrue(sheet["dispatch"]["seat"]["occupied"])
        assert_sheet_internally_consistent(self, sheet)

    def test_adopt_receipt_raises_rate_and_writes_no_review(self):
        self.catalog.record_handover_intake(DESK, {"manuscript_id": self.pending_id})
        result = self.catalog.register_handover_receipt(DESK, {
            "receipt_id": "RC-FLOW-ADOPT",
            "manuscript_id": self.pending_id,
            "decision": "adopt",
            "adopted_sources": 1})
        self.assertTrue(result["recorded"])
        self.assertEqual(result["dispatch_opinion"], "免复核")

        sheet = self.sheet()
        by_code = {e["code"]: e for e in sheet["editions"]}
        # 第二版读到两份采用稿
        self.assertEqual(by_code["v2"]["adoptions"], 2)
        self.assertEqual(by_code["v2"]["pending"], 0)
        expected = Fraction(2, 2001) - Fraction(1, 2000)
        self.assertEqual(expected, Fraction(1999, 4002000))
        self.assertEqual(sheet["delta_ratio"], "1999/4002000")
        self.assertGreater(sheet["delta"], 0)
        self.assertEqual(sheet["trend"], "上升")
        self.assertTrue(sheet["rising"])
        self.assertEqual(sheet["dispatch"]["opinion"], "免复核")
        self.assertEqual(sheet["dispatch"]["final_opinion"], "免复核")
        # 免复核后席位释放，但接件记录与“本班复核”措辞保留可审计
        seat = sheet["dispatch"]["seat"]
        self.assertFalse(seat["occupied"])
        self.assertEqual(seat["intake"]["label"], "本班复核")
        self.assertEqual(seat["intake"]["state"], "released")
        self.assertEqual(seat["intake"]["resolved"], "免复核")
        assert_sheet_internally_consistent(self, sheet)

    def test_flat_rate_also_waives_review(self):
        # 构造持平：两版同为 1/2000（给新版补登一份采用，同时把查阅量对齐到 2000
        # 的另一种方式是直接用自定义成对数据验证规则分支）。
        self.catalog.register_handover_lookups(DESK, {"editions": [
            {"code": "p", "label": "上版", "entries": [
                {"id": "P1", "state": "adopted"}, {"id": "P2", "state": "abandoned"}]},
            {"code": "q", "label": "新版", "entries": [
                {"id": "Q1", "state": "adopted"}, {"id": "Q2", "state": "abandoned"}]}]})
        sheet = self.catalog.handover_sheet(EDITOR, "p", "q")
        self.assertEqual(sheet["delta_ratio"], "0/1")
        self.assertEqual(sheet["trend"], "持平")
        self.assertEqual(sheet["dispatch"]["opinion"], "免复核")


class ConcurrencyAndPerformanceTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.catalog.seed_handover_scenario(with_third=True)

    def test_forty_concurrent_sheet_reads_p95_under_500ms(self):
        latencies = []
        errors = []
        lock = threading.Lock()

        def editor_loop(_worker):
            for _ in range(10):
                started = time.perf_counter()
                try:
                    sheet = self.catalog.handover_sheet(EDITOR)
                    elapsed = time.perf_counter() - started
                    with lock:
                        latencies.append(elapsed)
                    assert_sheet_internally_consistent(self, sheet)
                    self.assertEqual(sheet["delta_ratio"], "-1/4002000")
                except Exception as error:  # noqa: BLE001
                    with lock:
                        errors.append(error)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(editor_loop, range(4)))
        self.assertFalse(errors, errors)
        self.assertEqual(len(latencies), 40)
        p95 = percentile_95(latencies)
        self.assertLess(p95, 0.5, f"p95={p95:.4f}s latencies={sorted(latencies)}")

    def test_two_concurrent_retries_of_same_receipt_apply_once(self):
        payload = {"receipt_id": "RC-V2-BACKFILL", "manuscript_id": "LK-V2-0002",
                   "decision": "adopt"}
        gate = threading.Barrier(2)
        outcomes = []
        lock = threading.Lock()

        def retry(_):
            gate.wait(timeout=5)
            result = self.catalog.register_handover_receipt(DESK, payload)
            with lock:
                outcomes.append(result)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(retry, range(2)))

        self.assertEqual(len(outcomes), 2)
        self.assertEqual(sum(1 for r in outcomes if r["recorded"]), 1)
        self.assertEqual(sum(1 for r in outcomes if r.get("duplicate")), 1)

        with self.catalog.store.transaction() as db:
            receipt_count = db.execute(
                "SELECT COUNT(*) AS c FROM handover_receipts WHERE receipt_id=?",
                ("RC-V2-BACKFILL",)).fetchone()["c"]
            self.assertEqual(receipt_count, 1)
            v2 = handover.edition_view(db, "v2")
            v3 = handover.edition_view(db, "v3")
        # 第二版读到两份采用稿，第三版不增加采用稿
        self.assertEqual(v2["adoptions"], 2)
        self.assertEqual(v3["adoptions"], 0)

        sheet = self.catalog.handover_sheet(EDITOR)
        self.assertEqual(sheet["current"]["code"], "v2")
        self.assertEqual(sheet["current"]["adoptions"], 2)
        self.assertEqual(sheet["delta_ratio"], "1999/4002000")
        self.assertEqual(sheet["dispatch"]["opinion"], "免复核")

    def test_concurrent_keyed_retries_share_one_effect(self):
        payload = {"manuscript_id": "LK-V2-0002", "decision": "adopt"}
        gate = threading.Barrier(2)

        def retry(_):
            gate.wait(timeout=5)
            return self.catalog.edit(DESK, "handover-receipt", payload, "shared-receipt-key")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(retry, range(2)))
        # 幂等键重放读回同一结果；业务效果只有一次
        self.assertEqual(results, [results[0]] * 2)
        with self.catalog.store.transaction() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) AS c FROM handover_receipts WHERE lookup_id='LK-V2-0002'"
            ).fetchone()["c"], 1)
            self.assertEqual(handover.edition_view(db, "v2")["adoptions"], 2)

    def test_readers_never_see_half_applied_backfill(self):
        payload = {"receipt_id": "RC-SNAPSHOT", "manuscript_id": "LK-V2-0002",
                   "decision": "adopt"}
        # 回执已在一个未提交的写事务中登记：并发读必须仍读到旧快照，
        # 且差值与派单意见彼此对应。
        with self.catalog.store.transaction(write=True) as db:
            applied = handover.register_receipt(db, "tester", payload)
            self.assertTrue(applied["recorded"])
            with ThreadPoolExecutor(max_workers=1) as pool:
                old_sheet = pool.submit(self.catalog.handover_sheet, EDITOR).result(10)
            assert_sheet_internally_consistent(self, old_sheet)
            self.assertEqual(old_sheet["delta_ratio"], "-1/4002000")
            self.assertEqual(old_sheet["dispatch"]["opinion"], "等回执")
            self.assertEqual(old_sheet["current"]["adoptions"], 1)

        new_sheet = self.catalog.handover_sheet(EDITOR)
        assert_sheet_internally_consistent(self, new_sheet)
        self.assertEqual(new_sheet["delta_ratio"], "1999/4002000")
        self.assertEqual(new_sheet["dispatch"]["opinion"], "免复核")
        self.assertEqual(new_sheet["current"]["adoptions"], 2)

    def test_reads_during_backfill_always_match_one_registration_moment(self):
        sheets = []
        sheets_lock = threading.Lock()
        stop = threading.Event()

        def reader(_):
            while not stop.is_set():
                sheet = self.catalog.handover_sheet(EDITOR)
                assert_sheet_internally_consistent(self, sheet)
                with sheets_lock:
                    sheets.append(sheet)

        readers = [threading.Thread(target=reader, args=(i,), daemon=True) for i in range(4)]
        for thread in readers:
            thread.start()
        gate = threading.Barrier(2)

        def writer(_):
            gate.wait(timeout=5)
            return self.catalog.register_handover_receipt(DESK, {
                "receipt_id": "RC-RACE", "manuscript_id": "LK-V2-0002", "decision": "adopt"})

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(writer, range(2)))
        time.sleep(0.05)
        stop.set()
        for thread in readers:
            thread.join(2)
        self.assertGreater(len(sheets), 0)
        # 每张单都必须是自洽快照：只可能是“补登前”或“补登后”两种整刻状态
        for sheet in sheets:
            self.assertIn(sheet["delta_ratio"], ("-1/4002000", "1999/4002000"))
            if sheet["delta_ratio"] == "-1/4002000":
                self.assertEqual(sheet["dispatch"]["opinion"], "等回执")
            else:
                self.assertEqual(sheet["dispatch"]["opinion"], "免复核")


class HandoverHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {VIEW_TOKEN: READER, EDIT_TOKEN: EDITOR, PUBLISH_TOKEN: DESK}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.catalog.seed_handover_scenario()
        self.port = self.server.server_port

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None, headers=None, timeout=5):
        hdrs = dict(headers or {})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        if body is not None:
            hdrs["Content-Type"] = "application/json"
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            started = time.perf_counter()
            client.request(verb, path, json.dumps(body) if body is not None else None, hdrs)
            response = client.getresponse()
            raw = response.read()
            elapsed = time.perf_counter() - started
            return response.status, json.loads(raw.decode("utf-8")), elapsed
        finally:
            client.close()

    def test_http_auth_and_sheet_payload(self):
        status, body, _ = self.request("GET", "/v1/handover")
        self.assertEqual(status, 401)
        status, sheet, _ = self.request("GET", "/v1/handover", VIEW_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(sheet["delta_ratio"], "-1/4002000")
        self.assertEqual(sheet["trend"], "下降")
        # 未携带令牌的写请求同样被拦截
        status, _, _ = self.request("POST", "/v1/handover/receipts", None,
                                     {"manuscript_id": "LK-V2-0002", "decision": "adopt"})
        self.assertEqual(status, 401)
        # 已认证的 viewer 身份也可以登记中文决策回执
        status, body, _ = self.request("POST", "/v1/handover/receipts", VIEW_TOKEN,
                                       {"manuscript_id": "LK-V2-0002", "decision": "采用"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["recorded"])

    def test_http_forty_reads_p95_under_500ms(self):
        latencies = []
        lock = threading.Lock()

        def editor_loop(_):
            for _ in range(10):
                status, sheet, elapsed = self.request("GET", "/v1/handover", EDIT_TOKEN)
                self.assertEqual(status, 200)
                self.assertEqual(sheet["delta_ratio"], "-1/4002000")
                with lock:
                    latencies.append(elapsed)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(editor_loop, range(4)))
        self.assertEqual(len(latencies), 40)
        p95 = percentile_95(latencies)
        self.assertLess(p95, 0.5, f"http p95={p95:.4f}s")

    def test_http_seat_intake_and_concurrent_receipt_once(self):
        status, intake, _ = self.request("POST", "/v1/handover/seat-intake", EDIT_TOKEN,
                                         {"manuscript_id": "LK-V2-0002"})
        self.assertEqual(status, 200)
        self.assertEqual(intake["label"], "本班复核")

        payload = {"manuscript_id": "LK-V2-0002", "decision": "adopt",
                   "receipt_id": "RC-HTTP-BACKFILL"}
        gate = threading.Barrier(2)
        responses = []
        rlock = threading.Lock()

        def retry(_):
            gate.wait(timeout=5)
            status, body, _ = self.request(
                "POST", "/v1/handover/receipts", EDIT_TOKEN, payload,
                headers={"Idempotency-Key": "http-shared-receipt-key"})
            with rlock:
                responses.append((status, body))

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(retry, range(2)))
        self.assertTrue(all(status == 200 for status, _ in responses))
        sheet = self.catalog.handover_sheet(EDITOR)
        self.assertEqual(sheet["current"]["adoptions"], 2)
        self.assertEqual(sheet["dispatch"]["opinion"], "免复核")
        with self.catalog.store.transaction() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) AS c FROM handover_receipts WHERE receipt_id='RC-HTTP-BACKFILL'"
            ).fetchone()["c"], 1)


class HandoverCliTests(CatalogCase):
    def run_cli(self, *args, input_json=None):
        env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        return subprocess.run(
            [sys.executable, "-m", "app", "--db", str(self.database), *args],
            input=json.dumps(input_json) if input_json is not None else None,
            capture_output=True, text=True, timeout=20, cwd=str(REPO_ROOT), env=env)

    def test_cli_seed_sheet_receipt_flow(self):
        seeded = self.run_cli("--role", "publisher", "--actor", "cli-desk", "handover-seed")
        self.assertEqual(seeded.returncode, 0, seeded.stderr)
        self.assertEqual(json.loads(seeded.stdout)["previous"]["lookups"], 2000)

        read = self.run_cli("--role", "editor", "--actor", "cli-editor", "handover")
        self.assertEqual(read.returncode, 0, read.stderr)
        sheet = json.loads(read.stdout)
        self.assertEqual(sheet["delta_ratio"], "-1/4002000")
        self.assertEqual(sheet["dispatch"]["opinion"], "等回执")

        receipt = self.run_cli("--role", "editor", "--actor", "cli-editor",
                               "handover-receipt", "-", "--key", "cli-receipt-1",
                               input_json={"manuscript_id": "LK-V2-0002", "decision": "adopt"})
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        self.assertEqual(json.loads(receipt.stdout)["dispatch_opinion"], "免复核")

        after = self.run_cli("--role", "editor", "--actor", "cli-editor", "handover")
        final = json.loads(after.stdout)
        self.assertEqual(final["current"]["adoptions"], 2)
        self.assertEqual(final["delta_ratio"], "1999/4002000")
        self.assertEqual(final["dispatch"]["opinion"], "免复核")
