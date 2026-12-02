---
name: docaudit-ooxml-verifier
description: Deterministic + schema-guided Python OOXML (.docx) auditor and local stdio MCP server with zero heavy dependencies (1.84ms P95, 100% F1 on 48-doc benchmark). Reconstructs split <w:r>/<w:t> runs and gridSpan/vMerge tables to verify RMB uppercase/lowercase fen math, table column sums, header/footer project ID leaks, inverted dates, and cross-references before LLM review.
---

# DocAudit-Agent (`docaudit-ooxml-verifier`)

Hybrid deterministic OOXML parser + schema-guided verification pipeline for complex `.docx` tenders, engineering inspection reports, and legal contracts.

## Install & Run Locally

```bash
pip install git+https://github.com/wang-builds/docaudit-agent.git
```

### 1. Audit Any `.docx` File via CLI

```bash
# Built-in sample generation + strict audit
docaudit make-sample sample.docx
docaudit audit sample.docx --profile tender --format markdown --strict
```

Supported profiles: `general`, `tender`, `inspection`, `contract`. Pass `--use-llm` with OpenAI-compatible env vars to layer schema-guided semantic verification with strict verbatim-evidence grounding (`0` ungrounded hallucinations).

### 2. Local `stdio` MCP Server

```json
{
  "mcpServers": {
    "docaudit": {
      "command": "docaudit",
      "args": ["mcp"]
    }
  }
}
```

## Live Zero-Upload Browser Demo & Enterprise Customization

- Zero-upload HTML5 Workbench: https://wang-builds.github.io/docaudit-agent/
- Repository: https://github.com/wang-builds/docaudit-agent
- Need custom M1–M7 industry audit rules (structural inspection, pharma compliance, procurement)? Contact Yang He (`a3152557994@gmail.com` / `3152557994@qq.com`).
