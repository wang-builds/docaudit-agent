<div align="center">

# DocAudit-Agent

**Hybrid Deterministic + Schema-Guided AI Agent & MCP Server for Complex OOXML (`.docx`) Auditing**

面向招投标书、工程检测报告与商务合同的多阶段混合 AI 审查引擎（Python · Zero Heavy Dependencies · Standard MCP `stdio` Server · Browser Local Sandbox）

[![Tests](https://img.shields.io/badge/pytest-39%2F39_Passing-10b981?style=for-the-badge)](./tests/test_docaudit.py)
[![Benchmark](https://img.shields.io/badge/48--Doc_Benchmark-F1_100%25_(1.84ms_P95)-2563eb?style=for-the-badge)](./benchmarks/run_benchmark.py)
[![Live Demo](https://img.shields.io/badge/Live_Workbench-Zero--Upload_HTML5-f59e0b?style=for-the-badge)](https://wang-builds.github.io/docaudit-agent/)
[![MCP](https://img.shields.io/badge/MCP_Server-stdio_JSON--RPC_2.0-8b5cf6?style=for-the-badge)](#3-mcp-server-integration)
[![M8ven Score](https://m8ven.ai/badge/mcp/wang-builds-docaudit-agent-xuykxc?v=5cfc04500382ea379d5e6ae22167b9b4)](https://m8ven.ai/mcp/wang-builds-docaudit-agent-xuykxc?s=readme)

**Author & Maintainer：贺洋 (`Yang He`)** · Personal GitHub: [@a3152557994-ship-it](https://github.com/a3152557994-ship-it) · Contact: `a3152557994@gmail.com` / `3152557994@qq.com`

**第三方官方收录与评测核验（线上部署版 BidGuard Pro / `bid-docx-checker`）**：
- [mcptry 综合评测 86/100](https://mcptry.com/servers/io.github.a3152557994-ship-it/bid-docx-checker) · [Serverdex 法律政府类收录](https://serverdex.io/server/io-github-a3152557994-ship-it-bid-docx-checker) · Cloudflare 边缘 MCP 入口：`https://bidguard-pro-api.a3152557994.workers.dev/mcp`

👉 **[立即体验在线零上传交互工作台 (Live Demo)](https://wang-builds.github.io/docaudit-agent/)** 👈

</div>

---

## Why Not Pure LLM / Naive Prompting?

将几万字的招投标书或工程检测报告直接塞给大模型（或使用 Dify/Coze 默认切块 RAG）在工业生产中会遇到三个致命问题：
1. **OOXML 节点碎裂漏检**：Word 会把一个金额（例如 `¥123,500.00`）拆散成 `<w:r><w:t>¥123,</w:t></w:r><w:r><w:t>500.00</w:t></w:r>`，普通 XML/正则清洗极易漏检。
2. **大模型算术与分位幻觉**：LLM 对人民币大写换算（角分精度）、表格跨行合并后纵列加总、统计推定值与均值物理约束极易算错，且 Token 费用随文档页数线性暴涨。
3. **跨页眉/附表引用断裂**：固定字数切块会切断页眉编号、正文交叉引用（如 `见表 3.4.2`）与正文主体之间的关联上下文。

**DocAudit-Agent 的工程解法**：先用零依赖原生 OOXML 解析器重建文档结构树与二维网格坐标，通过 6 大确定性规则引擎 **0ms** 拦截硬伤，再通过 **Context Budgeting** 仅抽取高熵风险条款送入 **Schema-Guided 状态机（JSON Fence 剥离 + 自动自愈重试 + 原文子串防幻觉门禁）**。

---

## Architecture (4-Stage Verification Pipeline)

```mermaid
flowchart LR
    A[".docx Archive (OOXML)"] --> B["Stage 1: Native XML AST Parser\n(Coalesce <w:r>/<w:t> + Expand gridSpan/vMerge)"]
    B --> C["Stage 2: 6 Deterministic Auditors\n(RMB Fen, Table Sum, Header Leak, Dates, XRef, Signoff)"]
    B --> D["Stage 3: Context Budgeter\n(-45%~ Context Reduction)"]
    D --> E["Schema-Guided Async LLM Pass\n(JSON Repair + Bounded Retry)"]
    C --> F["Stage 4: Evidence Grounding Gate\n(Drop Unverified Hallucinations)"]
    E --> F
    F --> G["Coordinate-Linked Report (P# / T#R#C# / H#)\nCLI · MCP stdio · JSON · Markdown"]
```

---

## Reproducible Benchmark (48 Synthetic `.docx` Documents)

执行 `PYTHONPATH=src python3 benchmarks/run_benchmark.py`（36 份含跨 `<w:t>` 碎裂金额、合并表格错算、页眉串档、日期倒挂与悬空表号的缺陷文档 + 12 份全绿对照样本）：

| Evaluator | Precision | Recall | F1 Score | Clean False-Positive Rate | P95 Latency | Context Budget Reduction |
|---|---:|---:|---:|---:|---:|---:|
| **Naive XML Regex Baseline** | 100.00% | 37.50% | 54.55% | 0.00% | 0.31 ms | — |
| **DocAudit-Agent (Hybrid Pipeline)** | **100.00%** | **100.00%** | **100.00%** | **0.00%** | **1.84 ms** | **44.98%** |

---

## Core Engineering Capabilities

1. **OOXML 碎裂节点无损重组 & 合并单元格展开** (`src/docaudit/parser_ooxml.py`)
   - 独立处理 `word/document.xml`、`word/header*.xml`、`word/footer*.xml`；
   - 精确解析 `w:gridSpan`（横向跨列）与 `w:vMerge`（纵向跨行），输出带真实定位坐标（如 `P12`、`H1:P1`、`T1R4C3`）的 2D 表格矩阵。
2. **6 大确定性高危排雷引擎** (`src/docaudit/rules_engine.py`)
   - `R01_RMB_MISMATCH`：人民币中文大写到整数「分位」精度换算，双向对齐 `¥/￥/RMB/万元`；
   - `R02_TABLE_SUM_ERROR` / `R02_STAT_INVARIANT`：表格纵列累加核验 & 统计推定值不能大于均值等物理约束；
   - `R03_HEADER_CODE_LEAK` / `R03_PLACEHOLDER_LEFT`：页眉/页脚项目编号、单位名跨项目串档与 `【待填】` 残留拦截；
   - `R04_DATE_INVERSION`：开工/竣工、检测/验收、签发/有效期倒挂校验；
   - `R05_DANGLING_TABLE_REF`：捕获类似「见表 3.4.2」但全文无对应附表的编号断层；
   - `R06_MISSING_SECTION`：按 `tender` / `inspection` / `contract` 审查模板核验必备签审要素。
3. **MCP `stdio` 服务端 & 异步重试状态机** (`src/docaudit/mcp_server.py`, `src/docaudit/agent_pipeline.py`)
   - 暴露 3 个标准 MCP 工具：`audit_docx`、`audit_text_rules`、`verify_rmb_amount`；
   - 含 Schema 自愈重试（`max_llm_retries=2`）、优雅降级（`fallback_used`）及原文 `evidence in full_corpus` 防幻觉核验门禁。

---

## Quick Start

### 1. Run Zero-Dependency CLI

```bash
git clone https://github.com/wang-builds/docaudit-agent.git
cd docaudit-agent

# Generate a sample .docx with split-run RMB, header leak, and table sum traps
PYTHONPATH=src python3 -m docaudit make-sample /tmp/demo_trapped.docx

# Audit with tender profile
PYTHONPATH=src python3 -m docaudit audit /tmp/demo_trapped.docx --profile tender --format markdown
```

### 2. Run Tests & Benchmark

```bash
pytest -v
PYTHONPATH=src python3 benchmarks/run_benchmark.py
```

### 3. MCP Server Integration

Add to Claude Desktop / Cursor / Antigravity MCP config:

```json
{
  "mcpServers": {
    "docaudit-agent": {
      "command": "python3",
      "args": ["-m", "docaudit", "mcp"],
      "env": { "PYTHONPATH": "/path/to/docaudit-agent/src" }
    }
  }
}
```

---

## Author & Contact

Built & Maintained by **贺洋 (`Yang He`)** · GitHub Org [`wang-builds`](https://github.com/wang-builds) · Personal [`@a3152557994-ship-it`](https://github.com/a3152557994-ship-it) · Apple App Store Developer: **Yang He**  
Email: `a3152557994@gmail.com` / `3152557994@qq.com`
