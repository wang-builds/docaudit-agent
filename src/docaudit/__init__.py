"""DocAudit-Agent: Hybrid deterministic + agentic OOXML document auditor and MCP server."""

__version__ = "1.0.0"

from .models import AuditIssue, AuditReport, DocumentAST, Severity
from .parser_ooxml import DocxParseError, parse_docx_bytes, parse_docx_file
from .rules_engine import audit_ast, parse_chinese_rmb_to_fen
from .agent_pipeline import DocAuditPipeline

__all__ = [
    "__version__",
    "AuditIssue",
    "AuditReport",
    "DocumentAST",
    "Severity",
    "DocxParseError",
    "parse_docx_bytes",
    "parse_docx_file",
    "audit_ast",
    "parse_chinese_rmb_to_fen",
    "DocAuditPipeline",
]
