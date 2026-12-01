"""Comprehensive unit and integration test suite for DocAudit-Agent."""

import asyncio
from io import BytesIO, StringIO
import json
import os
import tempfile
import unittest
import zipfile

from docaudit.agent_pipeline import DocAuditPipeline, build_budgeted_context
from docaudit.cli import build_docx_bytes, main as cli_main
from docaudit.mcp_server import handle_rpc_message, run_stdio_server
from docaudit.parser_ooxml import DocxParseError, parse_docx_bytes
from docaudit.rules_engine import audit_ast, parse_chinese_rmb_to_fen


def _build_custom_xml_docx(body_xml: str, header_xml: str = "", footer_xml: str = "") -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f"<w:body>{body_xml}</w:body></w:document>"
            ).encode("utf-8"),
        )
        if header_xml:
            zf.writestr(
                "word/header1.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    f"{header_xml}</w:hdr>"
                ).encode("utf-8"),
            )
        if footer_xml:
            zf.writestr(
                "word/footer1.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    f"{footer_xml}</w:ftr>"
                ).encode("utf-8"),
            )
    return buf.getvalue()


class TestParserOOXML(unittest.TestCase):
    def test_split_runs_coalesced(self):
        raw = build_docx_bytes([["项目总价", "¥123,", "500.00", "元整"]])
        ast = parse_docx_bytes(raw)
        self.assertEqual(len(ast.paragraphs), 1)
        self.assertEqual(ast.paragraphs[0].text, "项目总价¥123,500.00元整")
        self.assertEqual(ast.paragraphs[0].raw_run_count, 4)

    def test_grid_span_and_vmerge_expanded(self):
        tbl = (
            "<w:tbl>"
            "<w:tr><w:tc><w:p><w:r><w:t>类别</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:tcPr><w:gridSpan w:val=\"2\"/></w:tcPr><w:p><w:r><w:t>金额明细</w:t></w:r></w:p></w:tc></w:tr>"
            "<w:tr><w:tc><w:tcPr><w:vMerge w:val=\"restart\"/></w:tcPr><w:p><w:r><w:t>硬件</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>主机</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>1000</w:t></w:r></w:p></w:tc></w:tr>"
            "<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p><w:r><w:t></w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>显示器</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>500</w:t></w:r></w:p></w:tc></w:tr>"
            "</w:tbl>"
        )
        ast = parse_docx_bytes(_build_custom_xml_docx(tbl))
        self.assertEqual(len(ast.tables), 1)
        t = ast.tables[0]
        self.assertEqual(t.row_count, 3)
        self.assertEqual(t.col_count, 3)
        self.assertEqual(t.rows[2][0].text, "硬件")
        self.assertTrue(t.rows[2][0].is_merged_continuation)
        self.assertEqual(t.rows[2][2].location, "T1R3C3")

    def test_corrupt_zip_raises(self):
        with self.assertRaises(DocxParseError):
            parse_docx_bytes(b"not a zip at all", "broken.docx")

    def test_missing_document_xml_raises(self):
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("hello.txt", "world")
        with self.assertRaises(DocxParseError):
            parse_docx_bytes(buf.getvalue(), "nodoc.docx")

    def test_tab_and_break_preserved(self):
        raw = _build_custom_xml_docx("<w:p><w:r><w:t>A</w:t><w:tab/><w:t>B</w:t><w:br/><w:t>C</w:t></w:r></w:p>")
        ast = parse_docx_bytes(raw)
        self.assertEqual(ast.paragraphs[0].text, "A\tB\nC")


class TestChineseRmbParser(unittest.TestCase):
    def test_basic_yuan(self):
        self.assertEqual(parse_chinese_rmb_to_fen("壹拾贰万叁仟元整"), 12300000)

    def test_jiao_fen_precision(self):
        self.assertEqual(parse_chinese_rmb_to_fen("伍佰零捌元肆角玖分"), 50849)

    def test_yi_scale(self):
        self.assertEqual(parse_chinese_rmb_to_fen("壹亿零伍拾万元整"), 10050000000)

    def test_zero_jiao_only_fen(self):
        self.assertEqual(parse_chinese_rmb_to_fen("壹佰元零伍分"), 10005)

    def test_shiyuan_implied_one(self):
        self.assertEqual(parse_chinese_rmb_to_fen("拾万元整"), 10000000)

    def test_non_rmb_returns_none(self):
        self.assertIsNone(parse_chinese_rmb_to_fen("普通中文说明"))


class TestDeterministicRules(unittest.TestCase):
    def test_rmb_mismatch_across_split_runs(self):
        raw = build_docx_bytes([["报价总额：人民币壹拾贰万", "叁仟元整（小写：¥123,", "500.00）"]])
        issues = audit_ast(parse_docx_bytes(raw))
        ids = {i.rule_id for i in issues}
        self.assertIn("R01_RMB_MISMATCH", ids)

    def test_rmb_exact_match_passes(self):
        raw = build_docx_bytes([["报价总额：人民币壹拾贰万叁仟肆佰伍拾陆元柒角捌分（小写：¥123,456.78）"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertFalse(any(i.rule_id == "R01_RMB_MISMATCH" for i in issues))

    def test_rmb_fen_difference_caught(self):
        raw = build_docx_bytes([["合同金额：壹仟元整（¥1000.01）"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R01_RMB_MISMATCH" for i in issues))

    def test_rmb_wan_yuan_unit_pairing(self):
        raw = build_docx_bytes([["人民币伍拾万元整（50万元），单价表（单位：万元）。"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertFalse(any(i.rule_id == "R01_RMB_MISMATCH" for i in issues))

    def test_table_sum_error_detected(self):
        raw = build_docx_bytes(
            paragraphs=[["设备清单"]],
            tables=[[
                ["序号", "名称", "费用(元)"],
                ["1", "主机", "80000"],
                ["2", "网络", "25000"],
                ["合计", "-", "100000"],
            ]],
        )
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R02_TABLE_SUM_ERROR" for i in issues))

    def test_table_sum_correct_passes(self):
        raw = build_docx_bytes(
            paragraphs=[["设备清单"]],
            tables=[[
                ["序号", "名称", "费用(元)"],
                ["1", "主机", "80000"],
                ["2", "网络", "25000"],
                ["合计", "-", "105000"],
            ]],
        )
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertFalse(any(i.rule_id == "R02_TABLE_SUM_ERROR" for i in issues))

    def test_statistical_contradiction_detected(self):
        raw = build_docx_bytes([["C30混凝土回弹强度平均值为 31.2 MPa，推定值为 34.5 MPa。"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R02_STAT_INVARIANT" for i in issues))

    def test_statistical_valid_passes(self):
        raw = build_docx_bytes([["C30混凝土回弹强度平均值为 34.5 MPa，推定值为 31.2 MPa。"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertFalse(any(i.rule_id == "R02_STAT_INVARIANT" for i in issues))

    def test_header_project_code_leak(self):
        raw = build_docx_bytes(
            paragraphs=[["项目编号：ZB-2026099 新建数据中心项目"]],
            headers=["项目编号：ZB-2024001 旧模板残余"],
        )
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R03_HEADER_CODE_LEAK" for i in issues))

    def test_header_company_leak(self):
        raw = build_docx_bytes(
            paragraphs=[["招标人：成都示例建设集团有限公司"]],
            headers=["重庆历史甲有限公司 内部用表"],
        )
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R03_HEADER_COMPANY_LEAK" for i in issues))

    def test_placeholder_detected(self):
        raw = build_docx_bytes([["委托方名称：【待填】，项目位于xx房屋。"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R03_PLACEHOLDER_LEFT" for i in issues))

    def test_date_chronology_inversion(self):
        raw = build_docx_bytes([["工程节点：开工日期为2026年06月01日，竣工日期为2026年05月10日。"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R04_DATE_INVERSION" for i in issues))

    def test_date_chronology_valid_passes(self):
        raw = build_docx_bytes([["工程节点：开工日期为2026年03月01日，竣工日期为2026年05月10日。"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertFalse(any(i.rule_id == "R04_DATE_INVERSION" for i in issues))

    def test_dangling_table_reference_caught(self):
        raw = build_docx_bytes([["实测结果见表 3.4.2 所示，未在附表中列出。"]])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertTrue(any(i.rule_id == "R05_DANGLING_TABLE_REF" for i in issues))

    def test_existing_table_reference_passes(self):
        raw = build_docx_bytes([
            ["表 3.4.2 实测数据明细表"],
            ["详细计算参数见表 3.4.2。"],
        ])
        issues = audit_ast(parse_docx_bytes(raw))
        self.assertFalse(any(i.rule_id == "R05_DANGLING_TABLE_REF" for i in issues))

    def test_tender_profile_missing_signoff(self):
        raw = build_docx_bytes([["本项目总报价为 100000 元。"]])
        issues = audit_ast(parse_docx_bytes(raw), profile="tender")
        self.assertTrue(any(i.rule_id == "R06_MISSING_SECTION" for i in issues))

    def test_tender_profile_complete_passes(self):
        raw = build_docx_bytes([["本项目总报价为 100000 元，法定代表人已签字盖章确认。"]])
        issues = audit_ast(parse_docx_bytes(raw), profile="tender")
        self.assertFalse(any(i.rule_id == "R06_MISSING_SECTION" for i in issues))


class _FlakyProvider:
    """Returns invalid JSON on attempt 1, valid JSON inside markdown fence on attempt 2."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    async def complete(self, prompt: str) -> str:
        idx = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return self.responses[idx]


class TestAgentPipeline(unittest.TestCase):
    def test_schema_repair_retry_succeeds(self):
        raw = build_docx_bytes([["违约责任：甲方单方有权无条件解除本合同，乙方不得异议。"]])
        provider = _FlakyProvider([
            "NOT VALID JSON AT ALL",
            '```json\n{"issues":[{"rule_id":"LLM01","category":"semantic","severity":"medium","location":"P1","title":"不对称条款","detail":"单方解约","evidence":"单方有权无条件解除本合同","suggestion":"改为对等"}]}\n```',
        ])
        pipe = DocAuditPipeline(provider=provider, max_llm_retries=2)
        report = pipe.audit_bytes(raw, "contract.docx")
        self.assertEqual(provider.calls, 2)
        self.assertEqual(report.metrics.llm_repairs, 1)
        self.assertFalse(report.metrics.fallback_used)
        self.assertEqual(report.metrics.llm_issues, 1)

    def test_hallucinated_evidence_is_dropped(self):
        raw = build_docx_bytes([["违约责任：双方协商解决。"]])
        provider = _FlakyProvider([
            '{"issues":[{"rule_id":"LLM99","category":"fake","severity":"high","location":"P1","title":"幻觉报错","detail":"不存在","evidence":"这是一段文档里根本不存在的原文","suggestion":"无"}]}'
        ])
        pipe = DocAuditPipeline(provider=provider)
        report = pipe.audit_bytes(raw, "clean.docx")
        self.assertEqual(report.metrics.llm_issues, 0)
        self.assertTrue(report.passed)

    def test_total_llm_failure_triggers_graceful_fallback(self):
        raw = build_docx_bytes([["违约金条款：逾期一日支付 0.05% 违约金。"]])
        provider = _FlakyProvider(["bad1", "bad2", "bad3"])
        pipe = DocAuditPipeline(provider=provider, max_llm_retries=2)
        report = pipe.audit_bytes(raw, "fallback.docx")
        self.assertTrue(report.metrics.fallback_used)
        self.assertEqual(report.metrics.llm_attempts, 3)
        self.assertTrue(report.passed)

    def test_context_budgeting_reduces_large_document(self):
        filler = [["第{}条 普通背景说明文字，不包含风险关键字，用于模拟长篇幅常规内容。".format(i)] for i in range(80)]
        filler.append(["违约责任：任何一方违约应承担全部直接损失赔偿。"])
        ast = parse_docx_bytes(build_docx_bytes(filler))
        budget = build_budgeted_context(ast, max_chars=900)
        self.assertLessEqual(budget.budgeted_chars, 900)
        self.assertGreater(budget.reduction_pct, 50.0)
        self.assertIn("违约责任", budget.packed_prompt)

    def test_clean_document_scores_100(self):
        raw = build_docx_bytes(
            paragraphs=[
                ["项目编号：OK-2026001 网络维护合同"],
                ["甲方：甲单位  乙方：乙单位，签订日期：2026年03月01日。"],
                ["合同总价人民币壹拾万元整（小写：¥100,000.00），双方签字盖章生效。"],
            ],
            headers=["项目编号：OK-2026001 网络维护合同"],
        )
        report = DocAuditPipeline().audit_bytes(raw, "clean.docx", profile="contract")
        self.assertTrue(report.passed)
        self.assertEqual(report.score, 100)
        self.assertEqual(len(report.issues), 0)

    def test_markdown_and_dict_serialization(self):
        report = DocAuditPipeline().audit_plain_text("合同金额壹仟元整（¥2000.00）")
        md = report.to_markdown()
        d = report.to_dict()
        self.assertIn("R01_RMB_MISMATCH", md)
        self.assertEqual(d["passed"], False)
        self.assertGreater(d["issue_count"], 0)


class TestMCPAndCLI(unittest.TestCase):
    def test_mcp_initialize_and_tools_list(self):
        init_res = handle_rpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "docaudit-agent")
        list_res = handle_rpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in list_res["result"]["tools"]}
        self.assertEqual(names, {"audit_docx", "audit_text_rules", "verify_rmb_amount"})

    def test_mcp_verify_rmb_amount_tool(self):
        res = handle_rpc_message({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "verify_rmb_amount",
                "arguments": {"chinese_amount": "壹拾万元整", "numeric_yuan": 100000.5},
            },
        })
        payload = json.loads(res["result"]["content"][0]["text"])
        self.assertFalse(payload["matched"])
        self.assertAlmostEqual(payload["diff_yuan"], 0.5)

    def test_mcp_stdio_loop_handles_notification_and_audit(self):
        req_lines = "\n".join([
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "audit_text_rules", "arguments": {"text": "金额：壹仟元整（¥1000.00）"}},
            }),
        ]) + "\n"
        out = StringIO()
        run_stdio_server(StringIO(req_lines), out)
        lines = [json.loads(line) for line in out.getvalue().strip().splitlines()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["id"], 10)
        payload = json.loads(lines[0]["result"]["content"][0]["text"])
        self.assertTrue(payload["passed"])

    def test_cli_make_sample_and_strict_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = os.path.join(tmp, "trapped.docx")
            self.assertEqual(cli_main(["make-sample", sample]), 0)
            rc = cli_main(["audit", sample, "--profile", "tender", "--format", "json", "--strict"])
            self.assertEqual(rc, 2)

    def test_cli_missing_file_returns_1(self):
        rc = cli_main(["audit", "/nonexistent/path/missing.docx"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
