"""Zero-dependency Model Context Protocol (MCP) stdio JSON-RPC 2.0 server."""

import json
import sys
from typing import Any, Dict, IO, Optional

from . import __version__
from .agent_pipeline import DocAuditPipeline
from .rules_engine import parse_chinese_rmb_to_fen

TOOLS_SCHEMA = [
    {
        "name": "audit_docx",
        "description": (
            "Audit a local OOXML (.docx) file using the 4-stage deterministic + structured "
            "verification pipeline and return coordinate-linked findings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or relative path to the .docx file."},
                "profile": {
                    "type": "string",
                    "enum": ["general", "tender", "inspection", "contract"],
                    "default": "general",
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "audit_text_rules",
        "description": "Run DocAudit deterministic & semantic verification rules on raw document text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Plain text clauses to audit."},
                "profile": {
                    "type": "string",
                    "enum": ["general", "tender", "inspection", "contract"],
                    "default": "general",
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "verify_rmb_amount",
        "description": "Convert formal Chinese uppercase RMB text to exact fen/yuan and compare against a numeric value.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "chinese_amount": {"type": "string", "description": "e.g. 壹拾贰万叁仟肆佰伍拾陆元柒角捌分"},
                "numeric_yuan": {"type": "number", "description": "Optional numeric yuan value to compare against."},
            },
            "required": ["chinese_amount"],
        },
    },
]


def handle_rpc_message(
    msg: Dict[str, Any],
    pipeline: Optional[DocAuditPipeline] = None,
) -> Optional[Dict[str, Any]]:
    """Process one JSON-RPC 2.0 MCP message and return response dict (or None for notifications)."""
    pipe = pipeline or DocAuditPipeline()
    method = msg.get("method", "")
    req_id = msg.get("id")

    # Notifications have no id and expect no reply
    if req_id is None:
        return None

    def ok(result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok(
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "docaudit-agent", "version": __version__},
            }
        )

    if method == "ping":
        return ok({})

    if method == "tools/list":
        return ok({"tools": TOOLS_SCHEMA})

    if method == "tools/call":
        params = msg.get("params") or {}
        tool_name = params.get("name")
        args = params.get("arguments") or {}

        try:
            if tool_name == "audit_docx":
                report = pipe.audit_file(args["path"], profile=args.get("profile", "general"))
                payload = report.to_dict()
            elif tool_name == "audit_text_rules":
                report = pipe.audit_plain_text(args["text"], profile=args.get("profile", "general"))
                payload = report.to_dict()
            elif tool_name == "verify_rmb_amount":
                cn_str = args["chinese_amount"]
                fen = parse_chinese_rmb_to_fen(cn_str)
                if fen is None:
                    raise ValueError(f"Could not parse Chinese RMB amount: {cn_str}")
                yuan = fen / 100.0
                payload = {"chinese_amount": cn_str, "fen": fen, "yuan": yuan}
                if "numeric_yuan" in args and args["numeric_yuan"] is not None:
                    num_fen = int(round(float(args["numeric_yuan"]) * 100))
                    payload["numeric_yuan"] = float(args["numeric_yuan"])
                    payload["matched"] = abs(fen - num_fen) == 0
                    payload["diff_yuan"] = (num_fen - fen) / 100.0
            else:
                return err(-32601, f"Unknown tool: {tool_name}")

            return ok(
                {
                    "content": [
                        {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}
                    ],
                    "isError": False,
                }
            )
        except Exception as exc:
            return ok(
                {
                    "content": [{"type": "text", "text": f"Tool error: {exc}"}],
                    "isError": True,
                }
            )

    return err(-32601, f"Method not found: {method}")


def run_stdio_server(
    stdin: Optional[IO[str]] = None,
    stdout: Optional[IO[str]] = None,
) -> None:
    """Run line-delimited JSON-RPC 2.0 MCP loop on stdio."""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    pipe = DocAuditPipeline()

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue

        resp = handle_rpc_message(msg, pipeline=pipe)
        if resp is not None:
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
