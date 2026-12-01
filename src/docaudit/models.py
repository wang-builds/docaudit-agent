"""Core data structures for OOXML AST nodes and structured audit reports."""

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    INFO = "info"


@dataclass
class ParagraphNode:
    """Single paragraph with reconstructed text across fragmented XML runs."""

    location: str  # e.g., "P12", "H1:P2", "F1:P1"
    section: str   # "body", "header", "footer"
    text: str
    style: str = ""
    raw_run_count: int = 1


@dataclass
class TableCell:
    """Normalized table cell expanded across gridSpan/vMerge spans."""

    row: int
    col: int
    text: str
    location: str  # e.g., "T1R2C3"
    is_merged_continuation: bool = False


@dataclass
class TableNode:
    """2D normalized grid representation of a Word table."""

    index: int
    rows: List[List[TableCell]] = field(default_factory=list)
    caption: str = ""

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def col_count(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    def to_plain_text(self) -> str:
        lines: List[str] = []
        for r in self.rows:
            lines.append(" | ".join(c.text.replace("\n", " ").strip() for c in r))
        return "\n".join(lines)


@dataclass
class DocumentAST:
    """Structured AST extracted from an OOXML (.docx) archive."""

    source_name: str
    paragraphs: List[ParagraphNode] = field(default_factory=list)
    headers: List[ParagraphNode] = field(default_factory=list)
    footers: List[ParagraphNode] = field(default_factory=list)
    tables: List[TableNode] = field(default_factory=list)
    raw_char_count: int = 0

    def full_body_text(self) -> str:
        return "\n".join(p.text for p in self.paragraphs if p.text.strip())


@dataclass
class AuditIssue:
    """Evidence-linked audit finding with deterministic or LLM provenance."""

    rule_id: str
    category: str
    severity: Severity
    location: str
    title: str
    detail: str
    evidence: str
    suggestion: str = ""
    source: str = "deterministic"  # "deterministic" or "llm_verified"

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["severity"] = self.severity.value
        return data


@dataclass
class PipelineMetrics:
    """Operational metrics recorded on every audit run."""

    elapsed_ms: float
    raw_chars: int
    budgeted_chars: int
    context_reduction_pct: float
    deterministic_issues: int
    llm_issues: int
    llm_attempts: int = 0
    llm_repairs: int = 0
    fallback_used: bool = False


@dataclass
class AuditReport:
    """Complete structured output of DocAudit-Agent."""

    document: str
    profile: str
    passed: bool
    score: int
    issues: List[AuditIssue]
    metrics: PipelineMetrics
    plan_steps: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "document": self.document,
            "profile": self.profile,
            "passed": self.passed,
            "score": self.score,
            "issue_count": len(self.issues),
            "issues": [i.to_dict() for i in self.issues],
            "metrics": asdict(self.metrics),
            "plan_steps": self.plan_steps,
        }

    def to_markdown(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        lines = [
            f"# DocAudit Report: `{self.document}`",
            "",
            f"- **Status**: {status} (Health Score: `{self.score}/100`)",
            f"- **Profile**: `{self.profile}` | **Findings**: `{len(self.issues)}`",
            (
                f"- **Pipeline**: `{self.metrics.elapsed_ms:.2f} ms` | "
                f"Context Budget: `{self.metrics.budgeted_chars}/{self.metrics.raw_chars}` chars "
                f"(`-{self.metrics.context_reduction_pct:.1f}%`)"
            ),
            "",
        ]
        if not self.issues:
            lines.append("No anomalies detected across deterministic and structured checks.")
            return "\n".join(lines)
        lines.append("## Findings")
        lines.append("")
        for idx, issue in enumerate(self.issues, 1):
            lines.append(
                f"{idx}. **[{issue.severity.value.upper()}]** `{issue.rule_id}` @ `{issue.location}` — **{issue.title}**"
            )
            lines.append(f"   - Detail: {issue.detail}")
            lines.append(f"   - Evidence: `{issue.evidence}`")
            if issue.suggestion:
                lines.append(f"   - Fix: {issue.suggestion}")
        return "\n".join(lines)
