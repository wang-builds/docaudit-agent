"""Reproducible benchmark comparing Naive Regex Baseline vs DocAudit-Agent across 48 synthetic .docx fixtures."""

from io import BytesIO
import json
import re
import time
from typing import Dict, List, Set, Tuple
import zipfile
import xml.etree.ElementTree as ET

from docaudit.agent_pipeline import DocAuditPipeline
from docaudit.cli import build_docx_bytes
from docaudit.rules_engine import parse_chinese_rmb_to_fen


# Baseline: typical naive flat XML-strip regex checker that misses split runs,
# ignores headers/footers, cannot sum tables or parse RMB fen, and skips cross-refs.
def naive_baseline_detect(docx_bytes: bytes) -> Set[str]:
    found: Set[str] = set()
    with zipfile.ZipFile(BytesIO(docx_bytes), "r") as zf:
        raw_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
    # Naive text extraction without joining fragmented runs reliably or inspecting headers/tables
    # Intentionally mimics naive single-run <w:t> inspection
    t_nodes = re.findall(r"<w:t[^>]*>(.*?)</w:t>", raw_xml)
    for txt in t_nodes:
        if "【待填】" in txt or "xx房屋" in txt:
            found.add("leak")
        # Naive RMB match only works if Chinese & Arabic appear in SAME single <w:t> node
        m = re.search(r"([壹贰叁肆伍陆柒捌玖拾佰仟万亿]+元整).*?[¥￥]([\d,]+(?:\.\d+)?)", txt)
        if m:
            fen = parse_chinese_rmb_to_fen(m.group(1))
            val = int(round(float(m.group(2).replace(",", "")) * 100))
            if fen is not None and fen != val:
                found.add("rmb")
    return found


def map_issue_to_bucket(rule_id: str) -> str:
    if rule_id.startswith("R01"):
        return "rmb"
    if rule_id.startswith("R02"):
        return "arith"
    if rule_id.startswith("R03"):
        return "leak"
    if rule_id.startswith("R04"):
        return "date"
    if rule_id.startswith("R05"):
        return "xref"
    return "other"


def generate_dataset() -> List[Tuple[str, bytes, Set[str]]]:
    """Build 48 realistic .docx samples (36 trapped multi-defect docs + 12 clean controls)."""
    dataset: List[Tuple[str, bytes, Set[str]]] = []

    filler = [f"第{k}条 常规通用技术标准说明、现场文明施工、档案资料移交与安全交底管理规范。" * 4 for k in range(36)]

    for i in range(12):
        # 1. Split-run RMB mismatch + header leak + dangling ref (12 cases)
        b = build_docx_bytes(
            paragraphs=[
                [f"项目编号：HT-20260{i:02d} 智慧园区工程合同 第{i}分册"],
                ["合同双方：甲方（示范中心）与乙方（工程公司），签订日期：2026年03月01日。"],
                ["总金额为人民币", "壹拾捌万", "伍仟元整（小写：¥185,", f"{i + 1}00.00）。"],
                [f"具体参数请见表 4.{i + 1}，双方签字盖章后生效。"],
            ] + [[line] for line in filler],
            headers=[f"项目编号：HT-20249{i:02d} 去年旧合同模板页眉"],
        )
        dataset.append((f"trapped_split_rmb_header_xref_{i}.docx", b, {"rmb", "leak", "xref"}))

    for i in range(12):
        # 2. Table sum arithmetic mismatch + date inversion + placeholder leak (12 cases)
        b = build_docx_bytes(
            paragraphs=[
                [f"项目编号：JG-20261{i:02d} 检测报告"],
                ["开工日期为2026年07月10日，竣工日期为2026年06月01日。"],
                ["现场复核对象：【待填】结构层，签字盖章栏已附。"],
            ] + [[line] for line in filler],
            tables=[[
                ["序号", "测区", "得分"],
                ["1", "A区", str(40 + i)],
                ["2", "B区", "35"],
                ["合计", "-", str(40 + i + 30)],
            ]],
        )
        dataset.append((f"trapped_table_date_placeholder_{i}.docx", b, {"arith", "date", "leak"}))

    for i in range(12):
        # 3. Statistical invariant contradiction + RMB fen error (12 cases)
        b = build_docx_bytes(
            paragraphs=[
                [f"项目编号：CS-20262{i:02d} 验收评审"],
                [f"混凝土回弹平均值为 {30 + i * 0.2:.1f} MPa，推定值为 {33 + i * 0.2:.1f} MPa。"],
                ["复核服务费人民币壹仟元整（小写：¥1,000.5", "0）。"],
            ] + [[line] for line in filler],
        )
        dataset.append((f"trapped_stat_fen_{i}.docx", b, {"arith", "rmb"}))

    for i in range(12):
        # 4. Clean controls (12 cases) — must produce 0 false positives
        b = build_docx_bytes(
            paragraphs=[
                [f"项目编号：CLEAN-2026{i:02d} 年度运维服务合同"],
                ["甲方：正规委托方有限公司  乙方：杭州数创引擎科技有限公司"],
                ["签订日期：2026年03月01日，开工日期：2026年03月05日，竣工日期：2026年12月01日。"],
                ["合同总金额人民币贰拾肆万伍仟元整（小写：¥245,000.00），详细见表 1.1。"],
                ["表 1.1 服务清单明细"],
                ["双方确认无误并签字盖章，运维响应SLA不超过2小时。"],
            ] + [[line] for line in filler],
            tables=[[
                ["序号", "服务项", "预算(元)"],
                ["1", "桌面巡检", "120000"],
                ["2", "网络保障", "125000"],
                ["合计", "-", "245000"],
            ]],
            headers=[f"项目编号：CLEAN-2026{i:02d} 年度运维服务合同"],
        )
        dataset.append((f"clean_control_{i}.docx", b, set()))

    return dataset


def evaluate(preds_list: List[Tuple[Set[str], Set[str], float]]) -> Dict[str, float]:
    tp = fp = fn = 0
    latencies: List[float] = []
    clean_fp_docs = 0
    clean_total = 0

    for pred, truth, ms in preds_list:
        latencies.append(ms)
        tp += len(pred & truth)
        fp += len(pred - truth)
        fn += len(truth - pred)
        if not truth:
            clean_total += 1
            if pred:
                clean_fp_docs += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    latencies.sort()
    p95 = latencies[int(len(latencies) * 0.95)] if latencies else 0.0
    avg_ms = sum(latencies) / len(latencies) if latencies else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision_pct": round(precision * 100, 2),
        "recall_pct": round(recall * 100, 2),
        "f1_pct": round(f1 * 100, 2),
        "clean_fpr_pct": round((clean_fp_docs / clean_total * 100) if clean_total else 0.0, 2),
        "avg_ms": round(avg_ms, 2),
        "p95_ms": round(p95, 2),
    }


def main() -> None:
    dataset = generate_dataset()
    pipe = DocAuditPipeline()

    base_rows: List[Tuple[Set[str], Set[str], float]] = []
    docaudit_rows: List[Tuple[Set[str], Set[str], float]] = []
    reductions: List[float] = []

    for name, raw_bytes, truth in dataset:
        t0 = time.perf_counter()
        b_pred = naive_baseline_detect(raw_bytes)
        base_rows.append((b_pred, truth, (time.perf_counter() - t0) * 1000.0))

        t1 = time.perf_counter()
        report = pipe.audit_bytes(raw_bytes, source_name=name, profile="general")
        d_pred = {map_issue_to_bucket(i.rule_id) for i in report.issues if map_issue_to_bucket(i.rule_id) != "other"}
        docaudit_rows.append((d_pred, truth, (time.perf_counter() - t1) * 1000.0))
        reductions.append(report.metrics.context_reduction_pct)

    summary = {
        "samples": len(dataset),
        "baseline_naive_regex": evaluate(base_rows),
        "docaudit_agent_hybrid": {
            **evaluate(docaudit_rows),
            "avg_context_reduction_pct": round(sum(reductions) / len(reductions), 2),
        },
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
