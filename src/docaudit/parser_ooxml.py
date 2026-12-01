"""Zero-dependency OOXML (.docx) AST parser resolving split runs and merged tables."""

from io import BytesIO
import re
from typing import Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile

from .models import DocumentAST, ParagraphNode, TableCell, TableNode

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"


class DocxParseError(ValueError):
    """Raised when an input file is not a valid OOXML .docx archive."""


def _natural_part_key(name: str) -> Tuple[int, str]:
    m = re.search(r"(\d+)", name)
    return (int(m.group(1)) if m else 0, name)


def _extract_paragraph_text(p_elem: ET.Element) -> Tuple[str, str, int]:
    """Reassemble text across fragmented <w:r>/<w:t> runs in reading order."""
    style = ""
    ppr = p_elem.find(f"{W}pPr")
    if ppr is not None:
        pstyle = ppr.find(f"{W}pStyle")
        if pstyle is not None:
            style = pstyle.attrib.get(f"{W}val", "")

    parts: List[str] = []
    run_count = 0

    for node in p_elem.iter():
        tag = node.tag
        if tag == f"{W}r":
            run_count += 1
        elif tag == f"{W}t" or tag == f"{W}delText":
            if node.text:
                parts.append(node.text)
        elif tag == f"{W}tab":
            parts.append("\t")
        elif tag in (f"{W}br", f"{W}cr"):
            parts.append("\n")

    text = "".join(parts).strip()
    return text, style, max(run_count, 1)


def _extract_cell_text(tc_elem: ET.Element) -> str:
    para_texts: List[str] = []
    for p in tc_elem.findall(f"{W}p"):
        t, _, _ = _extract_paragraph_text(p)
        if t:
            para_texts.append(t)
    return "\n".join(para_texts).strip()


def _parse_table(tbl_elem: ET.Element, table_idx: int, caption: str = "") -> TableNode:
    """Expand w:gridSpan and w:vMerge into a dense 2D cell matrix."""
    raw_rows = tbl_elem.findall(f"{W}tr")
    grid: List[List[TableCell]] = []
    active_vmerge: Dict[int, str] = {}

    for r_idx, tr in enumerate(raw_rows, start=1):
        row_cells: List[TableCell] = []
        col_cursor = 1

        for tc in tr.findall(f"{W}tc"):
            tc_pr = tc.find(f"{W}tcPr")
            span = 1
            vmerge_state: Optional[str] = None  # "restart" or "continue"

            if tc_pr is not None:
                gs = tc_pr.find(f"{W}gridSpan")
                if gs is not None:
                    try:
                        span = max(1, int(gs.attrib.get(f"{W}val", "1")))
                    except ValueError:
                        span = 1

                vm = tc_pr.find(f"{W}vMerge")
                if vm is not None:
                    val = vm.attrib.get(f"{W}val", "continue")
                    vmerge_state = "restart" if val == "restart" else "continue"

            cell_text = _extract_cell_text(tc)

            for offset in range(span):
                c_idx = col_cursor + offset
                loc = f"T{table_idx}R{r_idx}C{c_idx}"
                if vmerge_state == "continue" and c_idx in active_vmerge:
                    resolved = active_vmerge[c_idx]
                    row_cells.append(
                        TableCell(
                            row=r_idx,
                            col=c_idx,
                            text=resolved,
                            location=loc,
                            is_merged_continuation=True,
                        )
                    )
                else:
                    if vmerge_state == "restart":
                        active_vmerge[c_idx] = cell_text
                    else:
                        active_vmerge.pop(c_idx, None)

                    row_cells.append(
                        TableCell(
                            row=r_idx,
                            col=c_idx,
                            text=cell_text if offset == 0 else cell_text,
                            location=loc,
                            is_merged_continuation=(offset > 0),
                        )
                    )
            col_cursor += span

        grid.append(row_cells)

    return TableNode(index=table_idx, rows=grid, caption=caption)


def _parse_xml_paragraphs(xml_bytes: bytes, prefix: str, section: str) -> List[ParagraphNode]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise DocxParseError(f"Malformed XML in {prefix}: {exc}") from exc

    nodes: List[ParagraphNode] = []
    idx = 0
    for p in root.iter(f"{W}p"):
        text, style, run_count = _extract_paragraph_text(p)
        if text:
            idx += 1
            loc = f"{prefix}:P{idx}" if prefix else f"P{idx}"
            nodes.append(
                ParagraphNode(
                    location=loc,
                    section=section,
                    text=text,
                    style=style,
                    raw_run_count=run_count,
                )
            )
    return nodes


def parse_docx_bytes(data: bytes, source_name: str = "document.docx") -> DocumentAST:
    """Parse raw .docx bytes into a DocumentAST with paragraphs, headers, footers, and tables."""
    try:
        zf = zipfile.ZipFile(BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise DocxParseError(f"{source_name} is not a valid ZIP/OOXML container") from exc

    with zf:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise DocxParseError(f"{source_name} missing word/document.xml")

        try:
            doc_root = ET.fromstring(zf.read("word/document.xml"))
        except ET.ParseError as exc:
            raise DocxParseError(f"Malformed word/document.xml: {exc}") from exc

        body = doc_root.find(f"{W}body")
        if body is None:
            raise DocxParseError(f"{source_name} word/document.xml missing <w:body>")

        paragraphs: List[ParagraphNode] = []
        tables: List[TableNode] = []
        p_idx = 0
        t_idx = 0
        last_para_text = ""

        for child in body:
            if child.tag == f"{W}p":
                text, style, run_count = _extract_paragraph_text(child)
                if text:
                    p_idx += 1
                    paragraphs.append(
                        ParagraphNode(
                            location=f"P{p_idx}",
                            section="body",
                            text=text,
                            style=style,
                            raw_run_count=run_count,
                        )
                    )
                    last_para_text = text
            elif child.tag == f"{W}tbl":
                t_idx += 1
                caption = last_para_text if re.search(r"表\s*[\d一二三四五六七八九十.]|Table\s*\d+", last_para_text, re.I) else ""
                tables.append(_parse_table(child, t_idx, caption=caption))

        headers: List[ParagraphNode] = []
        footers: List[ParagraphNode] = []

        header_names = sorted(
            [n for n in names if re.match(r"^word/header\d*\.xml$", n)],
            key=_natural_part_key,
        )
        for idx, hname in enumerate(header_names, start=1):
            headers.extend(_parse_xml_paragraphs(zf.read(hname), f"H{idx}", "header"))

        footer_names = sorted(
            [n for n in names if re.match(r"^word/footer\d*\.xml$", n)],
            key=_natural_part_key,
        )
        for idx, fname in enumerate(footer_names, start=1):
            footers.extend(_parse_xml_paragraphs(zf.read(fname), f"F{idx}", "footer"))

    raw_chars = (
        sum(len(p.text) for p in paragraphs)
        + sum(len(h.text) for h in headers)
        + sum(len(f.text) for f in footers)
        + sum(len(c.text) for t in tables for r in t.rows for c in r if not c.is_merged_continuation)
    )

    return DocumentAST(
        source_name=source_name,
        paragraphs=paragraphs,
        headers=headers,
        footers=footers,
        tables=tables,
        raw_char_count=raw_chars,
    )


def parse_docx_file(path: str) -> DocumentAST:
    """Read a .docx file from disk and parse its OOXML AST."""
    with open(path, "rb") as f:
        return parse_docx_bytes(f.read(), source_name=path)
