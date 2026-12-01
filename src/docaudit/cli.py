"""Command-line interface and synthetic .docx fixture generator."""

import argparse
from io import BytesIO
import json
import sys
from typing import List, Optional, Sequence
import zipfile

from .agent_pipeline import DocAuditPipeline, OpenAICompatibleProvider
from .mcp_server import run_stdio_server
from .parser_ooxml import DocxParseError


def build_docx_bytes(
    paragraphs: Sequence[Sequence[str]],
    tables: Optional[Sequence[Sequence[Sequence[str]]]] = None,
    headers: Optional[Sequence[str]] = None,
    footers: Optional[Sequence[str]] = None,
) -> bytes:
    """Build a valid OOXML .docx binary in memory (supports split XML <w:r>/<w:t> runs)."""

    def esc(s: str) -> str:
        return (
            s.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    def make_p(runs: Sequence[str]) -> str:
        run_xml = "".join(f'<w:r><w:t xml:space="preserve">{esc(r)}</w:t></w:r>' for r in runs)
        return f"<w:p>{run_xml}</w:p>"

    body_parts = [make_p(runs) for runs in paragraphs]
    for tbl in tables or []:
        rows_xml = []
        for row in tbl:
            cells_xml = "".join(
                f"<w:tc><w:p><w:r><w:t>{esc(cell)}</w:t></w:r></w:p></w:tc>" for cell in row
            )
            rows_xml.append(f"<w:tr>{cells_xml}</w:tr>")
        body_parts.append(f"<w:tbl>{''.join(rows_xml)}</w:tbl>")

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_parts)}</w:body></w:document>"
    )

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
        for idx, htxt in enumerate(headers or [], start=1):
            hxml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f"{make_p([htxt])}</w:hdr>"
            )
            zf.writestr(f"word/header{idx}.xml", hxml.encode("utf-8"))
        for idx, ftxt in enumerate(footers or [], start=1):
            fxml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f"{make_p([ftxt])}</w:ftr>"
            )
            zf.writestr(f"word/footer{idx}.xml", fxml.encode("utf-8"))
    return buf.getvalue()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="docaudit", description="DocAudit-Agent OOXML Auditor & MCP Server")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_audit = sub.add_parser("audit", help="Audit a .docx file")
    p_audit.add_argument("path", help="Path to .docx file")
    p_audit.add_argument("--profile", default="general", choices=["general", "tender", "inspection", "contract"])
    p_audit.add_argument("--format", default="markdown", choices=["markdown", "json"])
    p_audit.add_argument("--use-llm", action="store_true", help="Enable OpenAI-compatible semantic pass via env vars")
    p_audit.add_argument("--strict", action="store_true", help="Exit 2 when critical/high findings exist")

    sub.add_parser("mcp", help="Run stdio MCP server")

    p_sample = sub.add_parser("make-sample", help="Write a demo trapped .docx file")
    p_sample.add_argument("out", help="Output .docx path")

    args = parser.parse_args(argv)

    if args.cmd == "mcp":
        run_stdio_server()
        return 0

    if args.cmd == "make-sample":
        data = build_docx_bytes(
            paragraphs=[
                ["项目编号：CG-20260088 某智慧园区弱电改造工程投标文件"],
                ["投标人：重庆某科技有限公司", "（已阅读并全面响应招标文件）"],
                ["一、报价汇总：投标总价人民币", "壹拾贰万", "叁仟元整（小写：¥123,5", "00.00）。"],
                ["二、项目节点：开工日期为2026年06月01日，竣工日期为2026年05月15日。"],
                ["详细清单指标见表 3.4.2 所示，法定代表人签字盖章见末页。"],
            ],
            tables=[
                [
                    ["分项", "预算金额(元)"],
                    ["核心交换机设备", "80000"],
                    ["综合布线与施工", "43500"],
                    ["合计", "120000"],
                ]
            ],
            headers=["项目编号：CG-20250011 历史备用模板页眉"],
        )
        with open(args.out, "wb") as f:
            f.write(data)
        print(f"Wrote sample trapped docx: {args.out}")
        return 0

    if args.cmd == "audit":
        provider = OpenAICompatibleProvider() if args.use_llm else None
        pipe = DocAuditPipeline(provider=provider)
        try:
            report = pipe.audit_file(args.path, profile=args.profile)
        except (DocxParseError, FileNotFoundError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        if args.format == "json":
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(report.to_markdown())

        if args.strict and not report.passed:
            return 2
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
