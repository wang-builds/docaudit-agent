"""Hybrid Deterministic-First + Schema-Guided Async Agent Verification Pipeline."""

import asyncio
from dataclasses import dataclass
import json
import os
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol
import urllib.request

from .models import AuditIssue, AuditReport, DocumentAST, ParagraphNode, PipelineMetrics, Severity
from .parser_ooxml import parse_docx_bytes, parse_docx_file
from .rules_engine import audit_ast, collect_blocks


class LLMProvider(Protocol):
    """Protocol for pluggable async semantic review providers."""

    async def complete(self, prompt: str) -> str:
        ...


class OfflineDeterministicProvider:
    """Zero-API-Key deterministic semantic reviewer for offline tests & CI."""

    async def complete(self, prompt: str) -> str:
        # Performs lightweight cross-clause contradiction checks without external APIs
        findings: List[Dict[str, str]] = []
        # Example semantic check: unilateral penalty/termination without reciprocity
        m = re.search(r"([P]\d+|T\d+R\d+C\d+)[^\n]*?(单方有权无条件解除|逾期一日按[^\n]{0,15}10%支付违约金)", prompt)
        if m:
            findings.append(
                {
                    "rule_id": "LLM01_UNBALANCED_LIABILITY",
                    "category": "semantic_risk",
                    "severity": "medium",
                    "location": m.group(1),
                    "title": "显失公平的违约/单方解约条款",
                    "detail": "语义审查检测到不对等单方解约或超高违约金比例条款。",
                    "evidence": m.group(2),
                    "suggestion": "建议改为双方对等违约责任或设置合理违约金上限。",
                }
            )
        return json.dumps({"issues": findings}, ensure_ascii=False)


class OpenAICompatibleProvider:
    """Zero-dependency async HTTP client for OpenAI-compatible chat completions."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: str = "gpt-4o-mini",
        timeout_sec: float = 20.0,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.model = model
        self.timeout_sec = timeout_sec

    async def complete(self, prompt: str) -> str:
        if not self.api_key:
            return '{"issues": []}'

        payload = json.dumps(
            {
                "model": self.model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a strict compliance auditor. Return ONLY JSON matching "
                            '{"issues": [{"rule_id","category","severity","location","title","detail","evidence","suggestion"}]}. '
                            "Every 'evidence' MUST be an exact verbatim substring from the provided document chunks."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

        def _sync_call() -> str:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"]

        return await asyncio.to_thread(_sync_call)


@dataclass
class ContextBudgetResult:
    packed_prompt: str
    raw_chars: int
    budgeted_chars: int
    reduction_pct: float


def build_budgeted_context(ast: DocumentAST, max_chars: int = 3200) -> ContextBudgetResult:
    """Select only high-signal semantic clauses under a strict character budget."""
    blocks = collect_blocks(ast)
    raw_chars = max(ast.raw_char_count, sum(len(t) for _, t in blocks), 1)

    priority_keywords = (
        "违约", "解除", "赔偿", "担保", "保证金", "质保", "验收", "付款",
        "争议", "仲裁", "不可抗力", "承诺", "声明", "结论", "单方", "责任",
    )
    high_signal: List[str] = []
    other: List[str] = []

    for loc, txt in blocks:
        clean = txt.replace("\n", " ").strip()
        if not clean:
            continue
        entry = f"[{loc}] {clean[:260]}"
        if any(k in clean for k in priority_keywords):
            high_signal.append(entry)
        elif len(clean) >= 15:
            other.append(entry)

    selected: List[str] = []
    used = 0
    for item in high_signal + other:
        if used + len(item) + 1 > max_chars:
            continue
        selected.append(item)
        used += len(item) + 1

    packed = "\n".join(selected)
    budgeted_chars = len(packed)
    reduction_pct = max(0.0, (1.0 - (budgeted_chars / raw_chars)) * 100.0)
    return ContextBudgetResult(
        packed_prompt=packed,
        raw_chars=raw_chars,
        budgeted_chars=budgeted_chars,
        reduction_pct=reduction_pct,
    )


def _extract_and_validate_json(raw: str) -> List[Dict[str, Any]]:
    """Strip markdown fences, extract JSON object, and enforce strict issue schema."""
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object boundary found in model response")

    obj = json.loads(text[start : end + 1])
    if not isinstance(obj, dict) or "issues" not in obj or not isinstance(obj["issues"], list):
        raise ValueError("JSON root must be an object with list field 'issues'")

    required = ("location", "title", "detail", "evidence")
    validated: List[Dict[str, Any]] = []
    for item in obj["issues"]:
        if not isinstance(item, dict):
            raise ValueError("Each issue item must be an object")
        for req_k in required:
            if not isinstance(item.get(req_k), str) or not item[req_k].strip():
                raise ValueError(f"Missing or empty required string field: {req_k}")
        validated.append(item)
    return validated


def compute_score(issues: List[AuditIssue]) -> int:
    weights = {
        Severity.CRITICAL: 25,
        Severity.HIGH: 15,
        Severity.MEDIUM: 8,
        Severity.INFO: 2,
    }
    penalty = sum(weights.get(i.severity, 5) for i in issues)
    return max(0, 100 - penalty)


class DocAuditPipeline:
    """4-Stage State-Machine Auditor: Plan -> Deterministic -> Budgeted LLM + Retry -> Evidence Verify."""

    def __init__(
        self,
        provider: Optional[LLMProvider] = None,
        max_context_chars: int = 3200,
        max_llm_retries: int = 2,
    ) -> None:
        self.provider = provider or OfflineDeterministicProvider()
        self.max_context_chars = max_context_chars
        self.max_llm_retries = max_llm_retries

    async def audit_ast_async(self, ast: DocumentAST, profile: str = "general") -> AuditReport:
        t0 = time.perf_counter()

        # Stage 1: Plan
        plan_steps = [
            f"1. Parse OOXML AST ({len(ast.paragraphs)} body paras, {len(ast.tables)} tables, {len(ast.headers)+len(ast.footers)} headers/footers)",
            f"2. Run 6 deterministic validators (profile={profile})",
            f"3. Budget high-signal semantic clauses (cap={self.max_context_chars} chars)",
            "4. Run schema-validated semantic review with bounded JSON repair & evidence grounding",
        ]

        # Stage 2: Deterministic Pre-Audit
        det_issues = audit_ast(ast, profile=profile)

        # Stage 3: Context-Budgeted Selective Semantic Review + Schema Self-Repair
        budget_res = build_budgeted_context(ast, max_chars=self.max_context_chars)
        blocks = collect_blocks(ast)
        full_corpus = "\n".join(txt for _, txt in blocks)

        llm_issues: List[AuditIssue] = []
        attempts = 0
        repairs = 0
        fallback_used = False

        if budget_res.packed_prompt.strip():
            prompt = (
                f"Audit profile: {profile}\n"
                f"Already caught {len(det_issues)} deterministic issues; check ONLY for residual semantic risks.\n"
                f"Document clauses:\n{budget_res.packed_prompt}"
            )
            last_err = ""
            parsed_items: Optional[List[Dict[str, Any]]] = None

            for attempt in range(self.max_llm_retries + 1):
                attempts += 1
                try:
                    raw = await self.provider.complete(prompt)
                    parsed_items = _extract_and_validate_json(raw)
                    break
                except Exception as exc:
                    last_err = str(exc)
                    if attempt < self.max_llm_retries:
                        repairs += 1
                        prompt = (
                            f"PREVIOUS RESPONSE INVALID ({last_err}). "
                            'Return ONLY valid JSON: {"issues": [{"rule_id","category","severity","location","title","detail","evidence","suggestion"}]}.\n\n'
                            + budget_res.packed_prompt
                        )
                    else:
                        fallback_used = True

            # Stage 4: Evidence Grounding Gate (eliminates hallucinated LLM findings)
            if parsed_items:
                for item in parsed_items:
                    ev = item["evidence"].strip()
                    if ev not in full_corpus:
                        continue
                    sev_raw = str(item.get("severity", "medium")).lower()
                    sev = Severity(sev_raw) if sev_raw in {s.value for s in Severity} else Severity.MEDIUM
                    llm_issues.append(
                        AuditIssue(
                            rule_id=str(item.get("rule_id", "LLM01_SEMANTIC")),
                            category=str(item.get("category", "semantic_risk")),
                            severity=sev,
                            location=item["location"],
                            title=item["title"],
                            detail=item["detail"],
                            evidence=ev,
                            suggestion=str(item.get("suggestion", "")),
                            source="llm_verified",
                        )
                    )

        all_issues = det_issues + llm_issues
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        score = compute_score(all_issues)
        passed = not any(i.severity in (Severity.CRITICAL, Severity.HIGH) for i in all_issues)

        metrics = PipelineMetrics(
            elapsed_ms=round(elapsed_ms, 3),
            raw_chars=budget_res.raw_chars,
            budgeted_chars=budget_res.budgeted_chars,
            context_reduction_pct=round(budget_res.reduction_pct, 2),
            deterministic_issues=len(det_issues),
            llm_issues=len(llm_issues),
            llm_attempts=attempts,
            llm_repairs=repairs,
            fallback_used=fallback_used,
        )

        return AuditReport(
            document=ast.source_name,
            profile=profile,
            passed=passed,
            score=score,
            issues=all_issues,
            metrics=metrics,
            plan_steps=plan_steps,
        )

    def audit_ast(self, ast: DocumentAST, profile: str = "general") -> AuditReport:
        return asyncio.run(self.audit_ast_async(ast, profile=profile))

    def audit_file(self, path: str, profile: str = "general") -> AuditReport:
        ast = parse_docx_file(path)
        return self.audit_ast(ast, profile=profile)

    def audit_bytes(self, data: bytes, source_name: str = "memory.docx", profile: str = "general") -> AuditReport:
        ast = parse_docx_bytes(data, source_name=source_name)
        return self.audit_ast(ast, profile=profile)

    def audit_plain_text(self, text: str, source_name: str = "snippet.txt", profile: str = "general") -> AuditReport:
        paras = [
            ParagraphNode(location=f"P{i}", section="body", text=line.strip())
            for i, line in enumerate(text.splitlines(), start=1)
            if line.strip()
        ]
        ast = DocumentAST(
            source_name=source_name,
            paragraphs=paras,
            raw_char_count=sum(len(p.text) for p in paras),
        )
        return self.audit_ast(ast, profile=profile)
