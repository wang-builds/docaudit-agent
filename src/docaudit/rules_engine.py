"""Deterministic high-precision audit rules over OOXML AST or plain text."""

import datetime
import re
from typing import Dict, List, Optional, Tuple

from .models import AuditIssue, DocumentAST, ParagraphNode, Severity, TableNode

CN_DIGITS: Dict[str, int] = {
    "零": 0, "〇": 0,
    "壹": 1, "一": 1,
    "贰": 2, "貳": 2, "二": 2,
    "叁": 3, "參": 3, "三": 3,
    "肆": 4, "四": 4,
    "伍": 5, "五": 5,
    "陆": 6, "陸": 6, "六": 6,
    "柒": 7, "七": 7,
    "捌": 8, "八": 8,
    "玖": 9, "九": 9,
}

CN_SMALL_UNITS: Dict[str, int] = {
    "拾": 10, "十": 10,
    "佰": 100, "百": 100,
    "仟": 1000, "千": 1000,
}

CN_SECTION_UNITS: Dict[str, int] = {
    "万": 10_000, "萬": 10_000,
    "亿": 100_000_000, "億": 100_000_000,
}


def parse_chinese_rmb_to_fen(text: str) -> Optional[int]:
    """Convert formal Chinese RMB text (e.g. '壹拾贰万叁仟肆佰伍拾陆元柒角捌分') into integer fen."""
    cleaned = re.sub(r"[\s人民币大写金额：:()（）]", "", text)
    if not cleaned:
        return None
    cleaned = cleaned.replace("圆", "元").rstrip("整正")
    if not cleaned:
        return None

    # Must contain at least one RMB scale or digit token to avoid false triggers.
    if not re.search(r"[壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万萬亿億元角分]", cleaned):
        return None

    yuan_part = cleaned
    dec_part = ""
    if "元" in cleaned:
        yuan_part, dec_part = cleaned.split("元", 1)
    elif "角" in cleaned or "分" in cleaned:
        yuan_part = ""
        dec_part = cleaned

    def _parse_section(sec: str) -> Optional[int]:
        if not sec:
            return 0
        total = 0
        section_val = 0
        current_num = 0
        has_token = False

        for ch in sec:
            if ch in CN_DIGITS:
                current_num = CN_DIGITS[ch]
                has_token = True
            elif ch in CN_SMALL_UNITS:
                unit = CN_SMALL_UNITS[ch]
                # Handle colloquial "拾万元" where 1 is implied before 拾
                val = current_num if current_num > 0 else 1
                section_val += val * unit
                current_num = 0
                has_token = True
            elif ch in CN_SECTION_UNITS:
                sec_unit = CN_SECTION_UNITS[ch]
                section_val += current_num
                if section_val == 0 and sec_unit == 10_000:
                    section_val = 1
                total += section_val * sec_unit
                section_val = 0
                current_num = 0
                has_token = True
            else:
                return None

        if not has_token:
            return None
        return total + section_val + current_num

    yuan_val = _parse_section(yuan_part) if yuan_part else 0
    if yuan_val is None:
        return None

    fen = yuan_val * 100
    if dec_part:
        jiao = 0
        fen_digit = 0
        m_jiao = re.search(r"([零〇壹一贰貳二叁參三肆四伍五陆陸六柒七捌八玖九])角", dec_part)
        m_fen = re.search(r"([零〇壹一贰貳二叁參三肆四伍五陆陸六柒七捌八玖九])分", dec_part)
        if m_jiao:
            jiao = CN_DIGITS[m_jiao.group(1)]
        if m_fen:
            fen_digit = CN_DIGITS[m_fen.group(1)]
        if not m_jiao and not m_fen and dec_part:
            return None
        fen += jiao * 10 + fen_digit

    return fen


_CN_RMB_PATTERN = re.compile(
    r"(?<![\d.])([零壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万萬亿億]{1,24}[圆元]"
    r"(?:[零壹贰貳叁參肆伍陆陸柒捌玖]角)?(?:[零壹贰貳叁參肆伍陆陸柒捌玖]分)?[整正]?)"
)
_ARABIC_RMB_PATTERN = re.compile(
    r"(?:[¥￥]|RMB\s*|小写[：:\s]*[¥￥]?)([\d,]+(?:\.\d+)?)\s*(万)?\s*元?"
)


def _extract_paired_arabic_fen(text: str) -> List[Tuple[int, str]]:
    results: List[Tuple[int, str]] = []
    # Match explicit currency markers or numbers followed by 元/万元
    explicit = re.finditer(
        r"(?:([¥￥]|RMB\s*|人民币\s*|小写[：:\s]*)\s*([\d,]+(?:\.\d+)?)\s*(万)?(?:\s*元)?|([\d,]+(?:\.\d+)?)\s*(万)?\s*元)",
        text,
        re.IGNORECASE,
    )
    for m in explicit:
        raw_num = m.group(2) or m.group(4)
        wan_flag = m.group(3) or m.group(5)
        if not raw_num:
            continue
        try:
            val = float(raw_num.replace(",", ""))
        except ValueError:
            continue
        if wan_flag:
            val *= 10_000.0
        fen = int(round(val * 100))
        results.append((fen, m.group(0).strip()))
    return results


def check_rmb_consistency(blocks: List[Tuple[str, str]]) -> List[AuditIssue]:
    """Rule R01: Verify Chinese uppercase RMB matches adjacent Arabic numeric amounts."""
    issues: List[AuditIssue] = []
    seen = set()

    for loc, text in blocks:
        cn_matches = list(_CN_RMB_PATTERN.finditer(text))
        if not cn_matches:
            continue
        arabic_vals = _extract_paired_arabic_fen(text)
        if not arabic_vals:
            continue

        for cm in cn_matches:
            cn_str = cm.group(1)
            # Guard against standalone scale words such as "万元" / "亿元"
            if not re.search(r"[壹贰貳叁參肆伍陆陸柒捌玖拾]", cn_str):
                continue
            cn_fen = parse_chinese_rmb_to_fen(cn_str)
            if cn_fen is None:
                continue

            # Pick the closest Arabic amount in character offset if multiple exist
            best_fen, best_raw = min(
                arabic_vals,
                key=lambda item: abs(text.find(item[1]) - cm.start()),
            )
            if abs(cn_fen - best_fen) >= 1:
                key = (loc, cn_str, best_raw)
                if key in seen:
                    continue
                seen.add(key)
                diff_yuan = (best_fen - cn_fen) / 100.0
                issues.append(
                    AuditIssue(
                        rule_id="R01_RMB_MISMATCH",
                        category="amount_consistency",
                        severity=Severity.CRITICAL,
                        location=loc,
                        title="人民币大小写金额不一致",
                        detail=(
                            f"大写金额「{cn_str}」换算为 ¥{cn_fen / 100:,.2f}，"
                            f"与相邻小写「{best_raw}」(¥{best_fen / 100:,.2f}) 相差 ¥{abs(diff_yuan):,.2f}。"
                        ),
                        evidence=f"{cn_str} vs {best_raw}",
                        suggestion="按合同/标书商务条款统一修正大小写金额至分位一致。",
                    )
                )
    return issues


def _parse_float(s: str) -> Optional[float]:
    cleaned = re.sub(r"[,，¥￥元%\s]", "", s)
    if not cleaned or not re.match(r"^-?\d+(?:\.\d+)?$", cleaned):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def check_table_arithmetic(tables: List[TableNode], blocks: List[Tuple[str, str]]) -> List[AuditIssue]:
    """Rule R02: Verify table column totals and engineering statistical invariants."""
    issues: List[AuditIssue] = []

    for tbl in tables:
        if tbl.row_count < 3 or tbl.col_count < 2:
            continue

        # Keep raw detail rows for the whole table and the current section.
        # A bad subtotal must never be carried forward into a grand total.
        header_texts = [c.text.strip() for c in tbl.rows[0]]
        details = []
        section_start = 0
        for idx, row in enumerate(tbl.rows[1:], start=1):
            if not row:
                continue
            label = row[0].text.strip().rstrip("：:").strip()
            if label not in {"合计", "总计", "小计", "汇总", "总金额"}:
                details.append(row)
                continue

            section = label == "小计" or (label == "合计" and idx < tbl.row_count - 1)
            data_rows = details[section_start:] if section else details
            section_start = len(details)
            if not data_rows:
                continue
            sum_row = row
            for c_idx in range(1, min(len(sum_row), tbl.col_count)):
                col_header = header_texts[c_idx] if c_idx < len(header_texts) else ""
                if any(skip in col_header for skip in ("序号", "编号", "年份", "比例", "单价", "税率")):
                    continue

                reported = _parse_float(sum_row[c_idx].text)
                if reported is None:
                    continue

                nums: List[float] = []
                valid_col = True
                for dr in data_rows:
                    if c_idx >= len(dr):
                        valid_col = False
                        break
                    cell_txt = dr[c_idx].text.strip()
                    if not cell_txt or cell_txt in ("-", "/", "—"):
                        nums.append(0.0)
                        continue
                    v = _parse_float(cell_txt)
                    if v is None:
                        valid_col = False
                        break
                    nums.append(v)

                if valid_col and nums:
                    actual_sum = sum(nums)
                    if abs(actual_sum - reported) >= 0.005:
                        issues.append(
                            AuditIssue(
                                rule_id="R02_TABLE_SUM_ERROR",
                                category="arithmetic_consistency",
                                severity=Severity.CRITICAL,
                                location=sum_row[c_idx].location,
                                title="表格明细与汇总不符",
                                detail=(
                                    f"列「{col_header or f'C{c_idx + 1}'}」明细累加为 {actual_sum:,.2f}，"
                                    f"但{label}行填写为 {reported:,.2f}（差额 {actual_sum - reported:+,.2f}）。"
                                ),
                                evidence=f"sum={actual_sum:.2f} != reported={reported:.2f}",
                                suggestion="重新核对明细行或更新合计行数值。",
                            )
                        )

    # Check statistical/engineering contradiction in narrative paragraphs
    stat_re = re.compile(
        r"平均值[为是：:\s]*(\d+(?:\.\d+)?)\s*(?:MPa|kN|mm)?[^。\n]{0,40}"
        r"推定值[为是：:\s]*(\d+(?:\.\d+)?)"
    )
    stat_rev_re = re.compile(
        r"推定值[为是：:\s]*(\d+(?:\.\d+)?)\s*(?:MPa|kN|mm)?[^。\n]{0,40}"
        r"平均值[为是：:\s]*(\d+(?:\.\d+)?)"
    )
    for loc, txt in blocks:
        m = stat_re.search(txt)
        if m:
            mean_v, est_v = float(m.group(1)), float(m.group(2))
            if est_v > mean_v:
                issues.append(
                    AuditIssue(
                        rule_id="R02_STAT_INVARIANT",
                        category="arithmetic_consistency",
                        severity=Severity.HIGH,
                        location=loc,
                        title="统计推定值大于平均值的物理矛盾",
                        detail=f"正文中推定值（{est_v}）高于平均值（{mean_v}），违反工程数理统计基本下限约束。",
                        evidence=m.group(0),
                        suggestion="核查原始测区数据及标准差扣减公式。",
                    )
                )
        m2 = stat_rev_re.search(txt)
        if m2:
            est_v, mean_v = float(m2.group(1)), float(m2.group(2))
            if est_v > mean_v:
                issues.append(
                    AuditIssue(
                        rule_id="R02_STAT_INVARIANT",
                        category="arithmetic_consistency",
                        severity=Severity.HIGH,
                        location=loc,
                        title="统计推定值大于平均值的物理矛盾",
                        detail=f"正文中推定值（{est_v}）高于平均值（{mean_v}），违反工程数理统计基本下限约束。",
                        evidence=m2.group(0),
                        suggestion="核查原始测区数据及标准差扣减公式。",
                    )
                )

    return issues


def check_cross_entity_leak(ast: DocumentAST, blocks: List[Tuple[str, str]]) -> List[AuditIssue]:
    """Rule R03: Detect header/footer project ID or company bleed-through and leftover template tokens."""
    issues: List[AuditIssue] = []

    code_re = re.compile(r"\b([A-Z]{2,8}-\d{4,10})\b")
    body_text = "\n".join(p.text for p in ast.paragraphs[:15])
    body_codes = set(code_re.findall(body_text))

    for node in ast.headers + ast.footers:
        hf_codes = set(code_re.findall(node.text))
        if body_codes and hf_codes and not (body_codes & hf_codes):
            issues.append(
                AuditIssue(
                    rule_id="R03_HEADER_CODE_LEAK",
                    category="cross_contamination",
                    severity=Severity.CRITICAL,
                    location=node.location,
                    title="页眉/页脚项目编号与正文串档残留",
                    detail=(
                        f"页眉/页脚编号 {sorted(hf_codes)} 与正文主编号 {sorted(body_codes)} 不一致，"
                        "存在复用旧模板未改全的废标/退件高风险。"
                    ),
                    evidence=f"HF={sorted(hf_codes)} vs Body={sorted(body_codes)}",
                    suggestion="统一将页眉页脚编号替换为当前项目主编号。",
                )
            )

    # Also detect conflicting company name in header vs body title block
    co_re = re.compile(r"([\u4e00-\u9fa5]{2,18}(?:有限公司|股份有限公司|集团公司))")
    title_cos = set()
    for p in ast.paragraphs[:8]:
        title_cos.update(co_re.findall(p.text))
    if title_cos:
        for node in ast.headers + ast.footers:
            hf_cos = set(co_re.findall(node.text))
            if hf_cos and not (hf_cos & title_cos):
                issues.append(
                    AuditIssue(
                        rule_id="R03_HEADER_COMPANY_LEAK",
                        category="cross_contamination",
                        severity=Severity.HIGH,
                        location=node.location,
                        title="页眉/页脚残留其他单位名称",
                        detail=f"页眉/页脚出现「{', '.join(sorted(hf_cos))}」，与首页主体单位「{', '.join(sorted(title_cos))}」不符。",
                        evidence=node.text[:80],
                        suggestion="核对是否误带入历史项目页眉并清理。",
                    )
                )

    placeholder_re = re.compile(
        r"(\[待填\]|【待填】|【待补充】|XXXX+|xx(?:公司|项目|房屋)|某(?:公司|工程|项目)|(?<![A-Za-z])TBD(?![A-Za-z])|TODO)"
    )
    for loc, txt in blocks:
        pm = placeholder_re.search(txt)
        if pm:
            issues.append(
                AuditIssue(
                    rule_id="R03_PLACEHOLDER_LEFT",
                    category="cross_contamination",
                    severity=Severity.HIGH,
                    location=loc,
                    title="发现未替换的模板占位符",
                    detail=f"文本中仍残留占位符「{pm.group(1)}」，交付前未完成清洗。",
                    evidence=pm.group(1),
                    suggestion="替换为正式业务名称、数值或删除模板标记。",
                )
            )

    return issues


def _parse_date(date_str: str) -> Optional[datetime.date]:
    m = re.match(r"(\d{4})[年\-/.](\d{1,2})[月\-/.](\d{1,2})日?", date_str)
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def check_date_chronology(blocks: List[Tuple[str, str]]) -> List[AuditIssue]:
    """Rule R04: Check labeled timeline milestones for chronological inversions."""
    issues: List[AuditIssue] = []
    pairs = [
        ("开工日期", "竣工日期", "竣工日期早于开工日期"),
        ("签订日期", "竣工日期", "竣工日期早于签订日期"),
        ("检测日期", "验收日期", "验收日期早于检测日期"),
        ("立项日期", "验收日期", "验收日期早于立项日期"),
        ("签发日期", "有效期至", "有效期至早于签发日期"),
        ("发布日期", "投标截止", "投标截止日期早于发布日期"),
    ]

    found: Dict[str, Tuple[datetime.date, str, str]] = {}
    label_re = re.compile(
        r"(开工日期|竣工日期|签订日期|检测日期|验收日期|立项日期|签发日期|有效期至|发布日期|投标截止(?:时间|日期)?)"
        r"[为：:\s]*(\d{4}[年\-/.]\d{1,2}[月\-/.]\d{1,2}日?)"
    )

    for loc, txt in blocks:
        for m in label_re.finditer(txt):
            lbl = m.group(1).replace("时间", "").replace("日期", "日期")
            if lbl.startswith("投标截止"):
                lbl = "投标截止"
            dt = _parse_date(m.group(2))
            if dt and lbl not in found:
                found[lbl] = (dt, loc, m.group(0))

    for earlier_lbl, later_lbl, msg in pairs:
        if earlier_lbl in found and later_lbl in found:
            dt1, loc1, ev1 = found[earlier_lbl]
            dt2, loc2, ev2 = found[later_lbl]
            if dt2 < dt1:
                issues.append(
                    AuditIssue(
                        rule_id="R04_DATE_INVERSION",
                        category="timeline_chronology",
                        severity=Severity.HIGH,
                        location=f"{loc1}/{loc2}",
                        title=f"关键时间线倒挂：{msg}",
                        detail=f"「{ev1}」晚于「{ev2}」，存在明显时序逻辑错误。",
                        evidence=f"{ev1} > {ev2}",
                        suggestion="核对档案原始时间戳并修正先后顺序。",
                    )
                )
    return issues


def check_cross_references(ast: DocumentAST, blocks: List[Tuple[str, str]]) -> List[AuditIssue]:
    """Rule R05: Detect dangling references like '见表 3.4.2' with no corresponding table caption."""
    issues: List[AuditIssue] = []

    defined_tables = set()
    ref_re = re.compile(r"(?:详见|参见|见|如)\s*(表\s*\d+(?:\.\d+)*)")
    def_re = re.compile(r"(?:^|[\s\n])(表\s*\d+(?:\.\d+)*)(?!\s*(?:中|所示|可见))")

    # Collect defined table labels from captions, headings, and first rows
    for p in ast.paragraphs:
        if not ref_re.search(p.text):
            for m in def_re.finditer(p.text):
                defined_tables.add(re.sub(r"\s+", "", m.group(1)))
        # Even if line has a reference, leading "表 X ..." might define a table
        m_lead = re.match(r"^\s*(表\s*\d+(?:\.\d+)*)\s*[\u4e00-\u9fa5A-Za-z：:]", p.text)
        if m_lead:
            defined_tables.add(re.sub(r"\s+", "", m_lead.group(1)))

    for tbl in ast.tables:
        if tbl.caption:
            for m in def_re.finditer(tbl.caption):
                defined_tables.add(re.sub(r"\s+", "", m.group(1)))
        for row in tbl.rows[:2]:
            for cell in row:
                for m in def_re.finditer(cell.text):
                    defined_tables.add(re.sub(r"\s+", "", m.group(1)))

    reported = set()
    for loc, txt in blocks:
        for rm in ref_re.finditer(txt):
            norm_ref = re.sub(r"\s+", "", rm.group(1))
            if norm_ref not in defined_tables and norm_ref not in reported:
                reported.add(norm_ref)
                issues.append(
                    AuditIssue(
                        rule_id="R05_DANGLING_TABLE_REF",
                        category="cross_reference",
                        severity=Severity.MEDIUM,
                        location=loc,
                        title=f"悬空图表引用：「{rm.group(1)}」无对应定义",
                        detail=f"正文在 {loc} 引用了「{rm.group(0)}」，但全文未检索到「{norm_ref}」标题或附表。",
                        evidence=rm.group(0),
                        suggestion="检查表格编号是否在删改增补后发生跳号，同步更新交叉引用。",
                    )
                )
    return issues


def check_mandatory_sections(full_text: str, profile: str) -> List[AuditIssue]:
    """Rule R06: Profile-specific mandatory section / signoff verification."""
    issues: List[AuditIssue] = []
    profile_reqs: Dict[str, List[Tuple[str, Tuple[str, ...]]]] = {
        "tender": [
            ("报价条款", ("报价", "总价", "金额")),
            ("法定代表人/授权签署栏", ("法定代表人", "授权委托", "签字", "盖章")),
        ],
        "inspection": [
            ("检测/鉴定依据规范", ("依据", "标准", "GB", "JGJ")),
            ("结论与签审栏", ("结论", "复核", "审定", "批准")),
        ],
        "contract": [
            ("合同主体（甲方/乙方）", ("甲方", "乙方")),
            ("签章落款栏", ("盖章", "签字", "签订日期")),
        ],
    }

    reqs = profile_reqs.get(profile, [])
    for label, keywords in reqs:
        if not any(kw in full_text for kw in keywords):
            issues.append(
                AuditIssue(
                    rule_id="R06_MISSING_SECTION",
                    category="completeness",
                    severity=Severity.HIGH,
                    location="DOC_GLOBAL",
                    title=f"缺少必备要素：{label}",
                    detail=f"在 `{profile}` 审查模板下，未检测到与「{label}」匹配的关键词 {keywords}。",
                    evidence=f"profile={profile}",
                    suggestion=f"补齐「{label}」章节或确认正式签章页未遗漏。",
                )
            )
    return issues


def collect_blocks(ast: DocumentAST) -> List[Tuple[str, str]]:
    """Collect normalized (location, text) blocks from body paragraphs, tables, headers, and footers."""
    blocks: List[Tuple[str, str]] = []
    for p in ast.paragraphs:
        blocks.append((p.location, p.text))
    for h in ast.headers:
        blocks.append((h.location, h.text))
    for f in ast.footers:
        blocks.append((f.location, f.text))
    for tbl in ast.tables:
        for row in tbl.rows:
            for cell in row:
                if not cell.is_merged_continuation and cell.text.strip():
                    blocks.append((cell.location, cell.text))
    return blocks


def audit_ast(ast: DocumentAST, profile: str = "general") -> List[AuditIssue]:
    """Run all 6 deterministic auditors over an OOXML DocumentAST."""
    blocks = collect_blocks(ast)
    full_text = "\n".join(txt for _, txt in blocks)

    issues: List[AuditIssue] = []
    issues.extend(check_rmb_consistency(blocks))
    issues.extend(check_table_arithmetic(ast.tables, blocks))
    issues.extend(check_cross_entity_leak(ast, blocks))
    issues.extend(check_date_chronology(blocks))
    issues.extend(check_cross_references(ast, blocks))
    issues.extend(check_mandatory_sections(full_text, profile))
    return issues
