"""Run the browser's example matrix through real Word tables in memory."""
import json
from pathlib import Path
import unittest

from docaudit.agent_pipeline import DocAuditPipeline
from docaudit.cli import build_docx_bytes


class GroupedTables(unittest.TestCase):
    def test_summary_locations(self):
        path = Path(__file__).with_name("table_cases.json")
        for case in json.loads(path.read_text(encoding="utf-8")):
            with self.subTest(case=case["case"]):
                table = [["品名", case.get("column", "金额")], *case["rows"]]
                sample = build_docx_bytes([["模拟报价单"]], tables=[table])
                report = DocAuditPipeline().audit_bytes(sample)
                self.assertEqual(
                    [i.location for i in report.issues if i.rule_id == "R02_TABLE_SUM_ERROR"],
                    [f"T1R{row}C2" for row in case["errors"]],
                )
