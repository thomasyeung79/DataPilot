"""V5.5 本地语义配置库离线回归测试：不读写 .env、不调用模型 API、不联网。"""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from src.agent_semantic import build_agent_semantic
from src.agent_ui import agent_binding_digest
from src.analysis_contract import build_contract
from src.semantic_catalog import (
    CATALOG_CONFIG_INVALID, CATALOG_DIR_ENV, CATALOG_FORMAT, CATALOG_FORMAT_VERSION,
    CATALOG_FINGERPRINT, CATALOG_IO, CATALOG_NOT_FOUND, CATALOG_REVISION,
    CATALOG_SCHEMA_CHANGED, CATALOG_TOO_LARGE, CATALOG_VERSION,
    MAX_ENVELOPE_BYTES, CatalogError, SemanticCatalog, _REVISION_KEYS,
    dataset_schema_fingerprint, default_catalog_dir,
)
from src.semantic_v5 import (
    EXAMPLE_SEMANTIC_JSON, SemanticError, build_plan, execute_plan, parse_semantic_config,
)


APP = str(Path(__file__).resolve().parents[1] / "app.py")
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO = pd.DataFrame({
    "location": ["A", "A", "B", "B", "C", "D", "A", "B"],
    "month": ["2026-01", "2026-02", "2026-01", "2026-02", "2026-01", "2026-02", "2026-02", "2026-02"],
    "income": [100, 300, 200, 80, 90, 0, 0, 120],
    "hours": [2, 10, 4, 4, 0, 0, 0, 2],
})
CHOICES = {"metric": "metric:total_income", "dimension": "dimension:location"}
QUESTION = "按地点统计总收入"


def envelope_bytes(source, **changes):
    payload = source.envelope()
    payload.update(changes)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


class CatalogCoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.catalog = SemanticCatalog(self.base)

    def revision_count(self):
        return sum(len(entry.revisions) for entry in self.catalog.list_entries())

    def revision_path(self, revision):
        return self.catalog._revision_path(revision.entry_id, revision.revision)

    def test_default_dir_is_app_user_data_dir_not_project_dirs(self):
        path = default_catalog_dir()
        self.assertEqual(path.name, "semantic_catalog")
        self.assertEqual(path.parent.name, "DataPilot")
        self.assertNotIn(PROJECT_ROOT, path.parents)
        self.assertNotIn("examples", path.parts)
        self.assertNotIn("data", path.parts)
        with patch.dict(os.environ, {CATALOG_DIR_ENV: str(PROJECT_ROOT / "data")}):
            with self.assertRaises(CatalogError) as raised:
                default_catalog_dir()
            self.assertEqual(raised.exception.category, CATALOG_IO)
        outside = self.base / "custom-catalog"
        with patch.dict(os.environ, {CATALOG_DIR_ENV: str(outside)}):
            self.assertEqual(default_catalog_dir(), outside.resolve())

    def test_schema_fingerprint_only_describes_field_structure(self):
        original = dataset_schema_fingerprint(DEMO)
        self.assertEqual(original, dataset_schema_fingerprint(DEMO.head(3)))
        self.assertEqual(len(original), 64)
        self.assertNotEqual(original, dataset_schema_fingerprint(
            DEMO.rename(columns={"income": "revenue"})))
        self.assertNotEqual(original, dataset_schema_fingerprint(
            DEMO[["hours", "income", "month", "location"]]))
        self.assertNotEqual(original, dataset_schema_fingerprint(
            DEMO.assign(income=DEMO["income"].astype(float))))
        with self.assertRaises(CatalogError):
            dataset_schema_fingerprint(object())

    def test_save_and_load_keep_immutable_revisions_and_metadata(self):
        self.assertEqual(self.catalog.list_entries(), ())
        first = self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO, label="示例口径")
        self.assertEqual(first.revision, 1)
        self.assertEqual(first.content_fingerprint,
                         parse_semantic_config(EXAMPLE_SEMANTIC_JSON, DEMO).fingerprint)
        self.assertEqual(first.schema_fingerprint, dataset_schema_fingerprint(DEMO))
        self.assertRegex(first.created_at_utc, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        raw = self.revision_path(first).read_bytes()
        envelope = json.loads(raw)
        self.assertEqual(set(envelope), _REVISION_KEYS)
        self.assertEqual(envelope["catalog_format_version"], CATALOG_FORMAT_VERSION)
        for forbidden in ("rows", "samples", "data", "source_path", "path", "api_key",
                          "base_url", "model", "sql", "credentials"):
            self.assertNotIn(forbidden, envelope)
        self.assertNotIn(b"C:\\Users", raw)
        self.assertNotIn(b"api_key", raw)
        self.assertNotIn(b"2026-01", raw)
        config, loaded = self.catalog.load_revision(first.entry_id, 1, DEMO)
        self.assertEqual(loaded, first)
        self.assertEqual(config.json_text, first.config_text)
        self.assertEqual(config.revision_token, first.binding_token())

        changed = json.loads(EXAMPLE_SEMANTIC_JSON)
        changed["fields"]["income"]["business_name"] = "营业收入"
        second = self.catalog.save_revision(
            first.entry_id, json.dumps(changed, ensure_ascii=False), DEMO)
        self.assertEqual(second.revision, 2)
        self.assertNotEqual(second.content_fingerprint, first.content_fingerprint)
        self.assertNotEqual(second.binding_token(), first.binding_token())
        self.assertEqual(self.revision_path(first).read_bytes(), raw)
        self.assertEqual([r.revision for r in self.catalog.list_entries()[0].revisions], [1, 2])
        self.assertEqual(self.revision_count(), 2)
        self.assertEqual([p.name for p in self.base.rglob(".tmp-*")], [])

    def test_strict_validation_and_size_limit_are_reused(self):
        for text, expected in (
            ("{}", CATALOG_CONFIG_INVALID),
            (json.dumps({**json.loads(EXAMPLE_SEMANTIC_JSON), "extra": 1}, ensure_ascii=False),
             CATALOG_CONFIG_INVALID),
            (json.dumps({**json.loads(EXAMPLE_SEMANTIC_JSON),
                         "fields": {**json.loads(EXAMPLE_SEMANTIC_JSON)["fields"],
                                    "missing": {}}}, ensure_ascii=False), CATALOG_CONFIG_INVALID),
            (" " * 70000, CATALOG_CONFIG_INVALID),
        ):
            with self.subTest(样本=text[:24]), self.assertRaises(CatalogError) as raised:
                self.catalog.save_new(text, DEMO)
            self.assertEqual(raised.exception.category, expected)
        self.assertEqual(self.revision_count(), 0)
        with self.assertRaises(SemanticError):
            parse_semantic_config("{", DEMO)

    def test_schema_change_requires_reconfirmation_everywhere(self):
        first = self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO)
        altered = DEMO.rename(columns={"income": "revenue"})
        with self.assertRaises(CatalogError) as raised:
            self.catalog.load_revision(first.entry_id, 1, altered)
        self.assertEqual(raised.exception.category, CATALOG_SCHEMA_CHANGED)
        with self.assertRaises(CatalogError) as raised:
            self.catalog.save_revision(first.entry_id, EXAMPLE_SEMANTIC_JSON, altered)
        self.assertEqual(raised.exception.category, CATALOG_SCHEMA_CHANGED)
        exported = self.catalog.export_revision(first.entry_id, 1)
        with self.assertRaises(CatalogError) as raised:
            self.catalog.import_revision(exported, altered)
        self.assertEqual(raised.exception.category, CATALOG_SCHEMA_CHANGED)
        self.assertEqual(self.revision_count(), 1)

    def test_corrupted_or_incompatible_envelopes_are_rejected_without_repair(self):
        first = self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO, label="示例")
        good = self.catalog.export_revision(first.entry_id, 1)
        valid = json.loads(good)
        bad_payloads = (
            (b'{"catalog_', CATALOG_FORMAT),
            (b"\xff\xfe", CATALOG_FORMAT),
            (b"x" * (MAX_ENVELOPE_BYTES + 1), CATALOG_TOO_LARGE),
            (envelope_bytes(first, catalog_format_version=999), CATALOG_VERSION),
            (envelope_bytes(first, unknown_key="leak"), CATALOG_FORMAT),
            (envelope_bytes(first, content_fingerprint="0" * 64), CATALOG_FINGERPRINT),
            (envelope_bytes(first, config_text=valid["config_text"].replace("收入", "营收")),
             CATALOG_FINGERPRINT),
            (envelope_bytes(first, schema_fingerprint="1" * 64), CATALOG_SCHEMA_CHANGED),
            (envelope_bytes(first, label="含控制\x01字符"), CATALOG_FORMAT),
            (envelope_bytes(first, revision=0), CATALOG_FORMAT),
            (envelope_bytes(first, entry_id="INVALID"), CATALOG_FORMAT),
        )
        for raw, expected in bad_payloads:
            with self.subTest(类别=expected), self.assertRaises(CatalogError) as raised:
                self.catalog.import_revision(raw, DEMO)
            self.assertEqual(raised.exception.category, expected)
        duplicate = json.dumps(valid, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        duplicate = duplicate.replace(b'"label":"', b'"label":"x","label":"', 1)
        with self.assertRaises(CatalogError) as raised:
            self.catalog.import_revision(duplicate, DEMO)
        self.assertEqual(raised.exception.category, CATALOG_FORMAT)
        self.assertEqual(self.revision_count(), 1)
        self.assertEqual(self.catalog.export_revision(first.entry_id, 1), good)

    def test_damaged_file_on_disk_blocks_loading_and_is_not_repaired(self):
        first = self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO)
        path = self.revision_path(first)
        original = path.read_bytes()
        damaged = b'{"broken":'
        path.write_bytes(damaged)
        with self.assertRaises(CatalogError) as raised:
            self.catalog.list_entries()
        self.assertEqual(raised.exception.category, CATALOG_FORMAT)
        with self.assertRaises(CatalogError):
            self.catalog.load_revision(first.entry_id, 1, DEMO)
        self.assertEqual(path.read_bytes(), damaged)
        # 修订序列不连续同样拒绝加载，不静默补号。
        path.write_bytes(original)
        r2 = self.catalog.save_revision(first.entry_id, EXAMPLE_SEMANTIC_JSON, DEMO)
        self.revision_path(first).unlink()
        with self.assertRaises(CatalogError) as raised:
            self.catalog.list_entries()
        self.assertEqual(raised.exception.category, CATALOG_REVISION)
        self.assertEqual(r2.revision, 2)

    def test_oversized_revision_is_rejected_before_unbounded_read(self):
        path = self.base / "oversized-revision.json"
        path.write_bytes(b"x" * (MAX_ENVELOPE_BYTES + 4096))
        with self.assertRaises(CatalogError) as raised:
            self.catalog._read_bytes(path)
        self.assertEqual(raised.exception.category, CATALOG_TOO_LARGE)

    def test_unknown_root_file_blocks_loading_instead_of_being_skipped(self):
        self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO)
        stray = self.catalog.entries_dir / "README.txt"
        stray.write_text("unexpected", encoding="utf-8")
        with self.assertRaises(CatalogError) as raised:
            self.catalog.list_entries()
        self.assertEqual(raised.exception.category, CATALOG_FORMAT)

    def test_atomic_write_never_overwrites_and_cleans_temp_files(self):
        first = self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO)
        path = self.revision_path(first)
        original = path.read_bytes()
        with self.assertRaises(CatalogError) as raised:
            self.catalog._write_revision(first)
        self.assertEqual(raised.exception.category, CATALOG_REVISION)
        self.assertEqual(path.read_bytes(), original)
        with patch("src.semantic_catalog.os.replace", side_effect=OSError("磁盘不可写")):
            with self.assertRaises(CatalogError) as raised:
                self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO)
            self.assertEqual(raised.exception.category, CATALOG_IO)
        self.assertEqual([p.name for p in self.base.rglob(".tmp-*")], [])
        self.assertEqual(self.revision_count(), 1)

    def test_export_import_roundtrip_creates_new_entry_without_overwriting(self):
        first = self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO, label="导出源")
        exported = self.catalog.export_revision(first.entry_id, 1)
        self.assertEqual(set(json.loads(exported)), _REVISION_KEYS)
        imported = self.catalog.import_revision(exported, DEMO)
        self.assertNotEqual(imported.entry_id, first.entry_id)
        self.assertEqual(imported.revision, 1)
        self.assertEqual(imported.content_fingerprint, first.content_fingerprint)
        self.assertEqual(imported.schema_fingerprint, first.schema_fingerprint)
        self.assertEqual(imported.label, first.label)
        self.assertEqual(self.revision_path(first).read_bytes(), exported)
        self.assertEqual(self.revision_count(), 2)
        config, loaded = self.catalog.load_revision(imported.entry_id, 1, DEMO)
        self.assertEqual(config.json_text, first.config_text)
        self.assertEqual(loaded, imported)
        with self.assertRaises(CatalogError) as raised:
            self.catalog.load_revision(first.entry_id, 2, DEMO)
        self.assertEqual(raised.exception.category, CATALOG_NOT_FOUND)
        with self.assertRaises(CatalogError) as raised:
            self.catalog.export_revision("f" * 32, 1)
        self.assertEqual(raised.exception.category, CATALOG_NOT_FOUND)

    def test_revision_change_invalidates_plan_approval_agent_task_and_contract(self):
        first = self.catalog.save_new(EXAMPLE_SEMANTIC_JSON, DEMO)
        # 内容完全不变，仅生成新修订；修订绑定令牌仍必须变化。
        second = self.catalog.save_revision(first.entry_id, EXAMPLE_SEMANTIC_JSON, DEMO)
        config_a, _ = self.catalog.load_revision(first.entry_id, 1, DEMO)
        config_b, _ = self.catalog.load_revision(first.entry_id, 2, DEMO)
        self.assertEqual(config_a.fingerprint, config_b.fingerprint)
        self.assertNotEqual(config_a.revision_token, config_b.revision_token)
        self.assertEqual(config_a.revision_token, first.binding_token())
        self.assertEqual(config_b.revision_token, second.binding_token())

        plan = build_plan(DEMO, config_a, "demo", QUESTION, CHOICES, confirmed=True)
        self.assertEqual(plan.revision_token, config_a.revision_token)
        with self.assertRaises(SemanticError) as raised:
            execute_plan(DEMO, plan, dataset_id="demo", config=config_b, question=QUESTION,
                         choices=CHOICES, confirmed=True)
        self.assertEqual(raised.exception.category, "BINDING_INVALID")

        semantic_a = build_agent_semantic(config_a, "demo", QUESTION, CHOICES)
        semantic_b = build_agent_semantic(config_b, "demo", QUESTION, CHOICES)
        self.assertNotEqual(semantic_a.binding, semantic_b.binding)
        self.assertNotEqual(build_contract(semantic_a).contract_id,
                            build_contract(semantic_b).contract_id)
        fake_config = SimpleNamespace(base_url="https://example.invalid/v1", model="mock",
                                      token_parameter="max_tokens", json_mode=False,
                                      max_output_tokens=1024)
        self.assertNotEqual(agent_binding_digest("demo", fake_config, config_a),
                            agent_binding_digest("demo", fake_config, config_b))
        self.assertNotEqual(agent_binding_digest("demo", fake_config, None),
                            agent_binding_digest("demo", fake_config, config_a))

    def test_no_catalog_keeps_existing_manual_flow(self):
        self.assertEqual(self.catalog.list_entries(), ())
        config = parse_semantic_config(EXAMPLE_SEMANTIC_JSON, DEMO)
        self.assertEqual(config.revision_token, "")
        plan = build_plan(DEMO, config, "demo", QUESTION, CHOICES, confirmed=True)
        self.assertEqual(plan.revision_token, "")
        result = execute_plan(DEMO, plan, dataset_id="demo", config=config,
                              question=QUESTION, choices=CHOICES, confirmed=True)
        self.assertFalse(result.truncated)
        self.assertEqual(hashlib.sha256(config.json_text.encode("utf-8")).hexdigest(),
                         config.fingerprint)


class CatalogUITests(unittest.TestCase):
    """Streamlit 页面回归：配置库为空时现有流程可用，载入修订后显示绑定。"""

    class Sample:
        name = "虚构演示.csv"
        content = (b"location,month,income,hours\n"
                   b"A,2026-01,100,2\nB,2026-02,80,4\nA,2026-02,300,10")

        def getvalue(self):
            return self.content

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.sample = self.Sample()

        def uploader(label=None, *args, **kwargs):
            if "CSV 或 XLSX" in str(label):
                return self.sample
            return None

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("streamlit.file_uploader", side_effect=uploader))
        self.stack.enter_context(patch("src.semantic_catalog.default_catalog_dir",
                                      return_value=self.base))
        self.stack.enter_context(patch("requests.sessions.Session.request",
                                      side_effect=AssertionError("离线测试禁止联网")))

    def app(self):
        result = AppTest.from_file(APP, default_timeout=30).run()
        self.assertFalse(result.exception)
        return result

    def test_empty_catalog_keeps_manual_workbench_usable(self):
        app = self.app()
        self.assertIn("保存为新配置", [item.label for item in app.button])
        self.assertTrue(any("配置库为空" in item.value for item in app.info))
        button = next(item for item in app.button if item.label == "校验并载入语义定义")
        button.click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("语义定义已载入" in item.value for item in app.success))

    def test_catalog_revision_can_be_selected_and_loaded_in_ui(self):
        SemanticCatalog(self.base).save_new(EXAMPLE_SEMANTIC_JSON, DEMO, label="界面载入")
        app = self.app()
        self.assertIn("载入所选修订", [item.label for item in app.button])
        self.assertIn("导出所选修订（JSON）", [item.label for item in app.download_button])
        next(item for item in app.button if item.label == "载入所选修订").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("已载入 r1" in item.value for item in app.success))
        self.assertTrue(any("配置库修订绑定" in item.value for item in app.caption))


if __name__ == "__main__":
    unittest.main()
