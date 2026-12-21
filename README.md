# DocAudit · Word 文档核查

一张报价表里，设备 80,000 元、布线 43,500 元，合计却填了 120,000 元。交给同事复核时，怎样让他一眼找到差额？

[打开在线演示](https://wang-builds.github.io/docaudit-agent/) · [查看核查规则](src/docaudit/rules_engine.py) · [联系贺洋](mailto:a3152557994@gmail.com?subject=DocAudit) · [软件实施与客户培训](https://github.com/a3152557994-ship-it)

1. 选**样本 A**，找到明细之和 123,500 元与合计 120,000 元之间的差额。回到原文核实哪一行需要修改。
2. 切换到**样本 B**，检查表中 42 分和 38 分为什么合计成了 75 分。
3. 切换到**样本 C**，查看金额相符的对照样本。未触发规则仍需人工复核。

[试算分组总计](https://wang-builds.github.io/docaudit-agent/#totals) · 两组小计 100 和 20，末行总计却写了 999。查看第 8 行第 2 列，把 999 改为 120 再核查。

每张表第一行是列名。“小计”和中间的“合计”按组核对，末行“合计”、“总计”、“汇总”和“总金额”核对全表明细，不重复加入小计。金额按分核对，单价、税率和编号等列不相加。多级嵌套和其他布局请人工复核。[分组测试数据](tests/table_cases.json)

演示使用模拟文档。沟通需求时请描述想查的字段和异常，不要附真实合同、投标文件或个人资料。

**English** · Check totals, dates and references in Word documents. [Try the sample quote](https://wang-builds.github.io/docaudit-agent/) or [run the local tests](tests/test_docaudit.py). The examples and benchmarks use synthetic data.

## 怎样定位到原文

Word 可能把一个金额拆成多个文本片段。解析器先拼回同一段内的文字，再展开合并的单元格。规则检查金额、表格合计、日期和交叉引用等问题，并给出段落或表格位置。可选的模型审查会把返回的证据与原文比对。

网页演示使用浏览器中的规则，下面的 Python 基准只衡量给定样本里的问题类别。合成样本得分不能代表真实合同的准确率。

## Architecture (4-Stage Verification Pipeline)

```mermaid
flowchart LR
    A[".docx Archive (OOXML)"] --> B["Stage 1: Native XML AST Parser\n(Coalesce <w:r>/<w:t> + Expand gridSpan/vMerge)"]
    B --> C["Stage 2: 6 Deterministic Auditors\n(RMB Fen, Table Sum, Header Leak, Dates, XRef, Signoff)"]
    B --> D["Stage 3: Context Budgeter\n(Select relevant excerpts)"]
    D --> E["Schema-Guided Async LLM Pass\n(JSON Repair + Bounded Retry)"]
    C --> F["Stage 4: Evidence Grounding Gate\n(Check evidence against source)"]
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

计分按每份样本中的问题类别统计，同一类别多处问题只计一次。测试脚本忽略未纳入计分的类别。速度随运行环境变化。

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
