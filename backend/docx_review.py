from __future__ import annotations

import copy
import difflib
import math
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from xml.etree import ElementTree as ET

from .providers import ProviderRequest, call_model

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"
NS = {"w": W_NS}

TOKEN_PATTERN = re.compile(r"\s+|[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]|[A-Za-z0-9]+(?:[._'\-][A-Za-z0-9]+)*|.")
ANCHOR_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9]{2,}")
NUMBER_TOKEN_PATTERN = re.compile(r"\d+(?:[.,:/-]\d+)*")

ET.register_namespace("w", W_NS)

DEFAULT_ROLE_PROMPT = (
    "You are an expert bilingual translation reviewer. "
    "Revise the target translation against the source paragraph."
)
DEFAULT_FORMAT_PROMPT = (
    "Improve accuracy, terminology consistency, and natural fluency. "
    "Output revised target paragraph only with no explanation."
)


@dataclass(slots=True)
class ReviewResult:
    output_docx: Path
    total_tokens: int
    changed_paragraphs: int
    total_paragraphs: int


class ReviewCancelled(RuntimeError):
    """Raised when a review job is cancelled by the user."""


@dataclass(slots=True)
class _ParagraphItem:
    original_index: int
    text: str


def review_translation_document(
    source_docx: Path,
    target_docx: Path,
    output_docx: Path,
    provider_config: ProviderRequest,
    role_prompt: str,
    format_prompt: str,
    reviewer: str = "AI Reviewer",
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_callback: Callable[[], bool] | None = None,
) -> ReviewResult:
    source_paragraphs = extract_docx_paragraphs(source_docx)
    target_paragraphs = extract_docx_paragraphs(target_docx)

    if not target_paragraphs:
        raise ValueError("Target document does not contain reviewable paragraphs.")

    role_prompt = (role_prompt or "").strip() or DEFAULT_ROLE_PROMPT
    format_prompt = (format_prompt or "").strip() or DEFAULT_FORMAT_PROMPT

    # Minimal paragraph alignment layer:
    # - normal 1:1 mapping
    # - split-aware 1:2 mapping (one source -> two consecutive target paragraphs)
    aligned_target_to_source = _build_min_alignment_map(source_paragraphs, target_paragraphs)

    revised_paragraphs: list[str] = []
    total_tokens = 0
    total = len(target_paragraphs)
    processed = 0
    last_source_index = 0 if source_paragraphs else None

    if progress_callback is not None:
        progress_callback(0, total)

    for index, target_text in enumerate(target_paragraphs):
        if cancel_callback is not None and cancel_callback():
            raise ReviewCancelled("Review cancelled by user.")

        if not target_text.strip():
            revised_paragraphs.append(target_text)
            processed += 1
            if progress_callback is not None:
                progress_callback(processed, total)
            continue

        mapped_source_index = aligned_target_to_source.get(index)
        if mapped_source_index is None:
            if index < len(source_paragraphs):
                mapped_source_index = index
            else:
                mapped_source_index = last_source_index
        else:
            last_source_index = mapped_source_index

        source_text = ""
        if mapped_source_index is not None and 0 <= mapped_source_index < len(source_paragraphs):
            source_text = source_paragraphs[mapped_source_index]

        user_prompt = _build_paragraph_prompt(format_prompt, source_text, target_text, index + 1)
        revised_text, usage = call_model(provider_config, role_prompt, user_prompt)
        revised_paragraphs.append(_sanitize_revision_output(revised_text, fallback=target_text))
        total_tokens += max(0, usage)

        processed += 1
        if progress_callback is not None:
            progress_callback(processed, total)

    if cancel_callback is not None and cancel_callback():
        raise ReviewCancelled("Review cancelled by user.")

    changed_paragraphs = apply_tracked_changes(target_docx, revised_paragraphs, output_docx, reviewer=reviewer)

    return ReviewResult(
        output_docx=output_docx,
        total_tokens=total_tokens,
        changed_paragraphs=changed_paragraphs,
        total_paragraphs=len(target_paragraphs),
    )


def extract_docx_paragraphs(docx_path: Path) -> list[str]:
    with zipfile.ZipFile(docx_path, "r") as archive:
        xml_bytes = archive.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs = root.findall(".//w:p", NS)
    return [_paragraph_text(paragraph) for paragraph in paragraphs]


def apply_tracked_changes(target_docx: Path, revised_paragraphs: list[str], output_docx: Path, reviewer: str) -> int:
    output_docx.parent.mkdir(parents=True, exist_ok=True)

    changed_paragraphs = 0
    revision_date = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    with zipfile.ZipFile(target_docx, "r") as source_archive:
        file_entries = source_archive.infolist()
        original_files = {entry.filename: source_archive.read(entry.filename) for entry in file_entries}

    document_xml = original_files.get("word/document.xml")
    if document_xml is None:
        raise ValueError("Invalid DOCX: word/document.xml is missing.")

    root = ET.fromstring(document_xml)
    paragraphs = root.findall(".//w:p", NS)
    revision_id = _next_revision_id(root)

    for index, paragraph in enumerate(paragraphs):
        if index >= len(revised_paragraphs):
            break

        old_text = _paragraph_text(paragraph)
        new_text = revised_paragraphs[index]
        if old_text == new_text:
            continue

        revision_id = _replace_paragraph_with_revision(
            paragraph,
            old_text=old_text,
            new_text=new_text,
            reviewer=reviewer,
            revision_date=revision_date,
            start_revision_id=revision_id,
        )
        changed_paragraphs += 1

    original_files["word/document.xml"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)

    if "word/settings.xml" in original_files:
        original_files["word/settings.xml"] = _enable_track_revisions(original_files["word/settings.xml"])

    with zipfile.ZipFile(output_docx, "w", compression=zipfile.ZIP_DEFLATED) as out_archive:
        for entry in file_entries:
            out_archive.writestr(entry, original_files[entry.filename])

    return changed_paragraphs


def _next_revision_id(root: ET.Element) -> int:
    max_id = 0
    for tag in ("w:ins", "w:del"):
        for node in root.findall(f".//{tag}", NS):
            value = node.get(_qn("w:id"), "0")
            if value.isdigit():
                max_id = max(max_id, int(value))
    return max_id + 1


def _replace_paragraph_with_revision(
    paragraph: ET.Element,
    old_text: str,
    new_text: str,
    reviewer: str,
    revision_date: str,
    start_revision_id: int,
) -> int:
    run_properties = _first_run_properties(paragraph)
    paragraph_properties = paragraph.find("w:pPr", NS)
    for child in list(paragraph):
        if paragraph_properties is not None and child is paragraph_properties:
            continue
        paragraph.remove(child)

    revision_id = start_revision_id
    for op, text in _build_mixed_diff_segments(old_text, new_text):
        if not text:
            continue
        if op == "equal":
            _append_plain_run(paragraph, text, run_properties)
            continue
        if op == "delete":
            _append_revision_run(
                paragraph=paragraph,
                text=text,
                run_properties=run_properties,
                revision_kind="del",
                revision_id=revision_id,
                reviewer=reviewer,
                revision_date=revision_date,
            )
            revision_id += 1
            continue
        if op == "insert":
            _append_revision_run(
                paragraph=paragraph,
                text=text,
                run_properties=run_properties,
                revision_kind="ins",
                revision_id=revision_id,
                reviewer=reviewer,
                revision_date=revision_date,
            )
            revision_id += 1
            continue

    return revision_id


def _build_mixed_diff_segments(old_text: str, new_text: str) -> list[tuple[str, str]]:
    old_tokens = _tokenize_for_diff(old_text)
    new_tokens = _tokenize_for_diff(new_text)
    matcher = difflib.SequenceMatcher(a=old_tokens, b=new_tokens, autojunk=False)

    segments: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        old_chunk = "".join(old_tokens[i1:i2])
        new_chunk = "".join(new_tokens[j1:j2])
        if tag == "equal":
            if old_chunk:
                segments.append(("equal", old_chunk))
            continue
        if tag == "delete":
            if old_chunk:
                segments.append(("delete", old_chunk))
            continue
        if tag == "insert":
            if new_chunk:
                segments.append(("insert", new_chunk))
            continue
        # replace
        if old_chunk:
            segments.append(("delete", old_chunk))
        if new_chunk:
            segments.append(("insert", new_chunk))

    merged: list[tuple[str, str]] = []
    for op, text in segments:
        if not text:
            continue
        if merged and merged[-1][0] == op:
            merged[-1] = (op, merged[-1][1] + text)
        else:
            merged.append((op, text))
    return merged


def _tokenize_for_diff(text: str) -> list[str]:
    if not text:
        return []
    return TOKEN_PATTERN.findall(text)


def _append_plain_run(paragraph: ET.Element, text: str, run_properties: ET.Element | None) -> None:
    run = ET.SubElement(paragraph, _qn("w:r"))
    if run_properties is not None:
        run.append(copy.deepcopy(run_properties))
    _append_text_nodes(run, text, is_deletion=False)


def _append_revision_run(
    paragraph: ET.Element,
    text: str,
    run_properties: ET.Element | None,
    revision_kind: str,
    revision_id: int,
    reviewer: str,
    revision_date: str,
) -> None:
    wrapper = ET.SubElement(
        paragraph,
        _qn(f"w:{revision_kind}"),
        {
            _qn("w:id"): str(revision_id),
            _qn("w:author"): reviewer,
            _qn("w:date"): revision_date,
        },
    )
    run = ET.SubElement(wrapper, _qn("w:r"))
    if run_properties is not None:
        run.append(copy.deepcopy(run_properties))
    _append_text_nodes(run, text, is_deletion=(revision_kind == "del"))


def _append_text_nodes(run: ET.Element, text: str, is_deletion: bool) -> None:
    parts = re.split(r"(\n|\t)", text)
    for part in parts:
        if not part:
            continue
        if part == "\n":
            ET.SubElement(run, _qn("w:br"))
            continue
        if part == "\t":
            ET.SubElement(run, _qn("w:tab"))
            continue

        tag = _qn("w:delText") if is_deletion else _qn("w:t")
        text_node = ET.SubElement(run, tag)
        if _needs_xml_space_preserve(part):
            text_node.set(f"{{{XML_NS}}}space", "preserve")
        text_node.text = part


def _first_run_properties(paragraph: ET.Element) -> ET.Element | None:
    for run in paragraph.findall("w:r", NS):
        run_properties = run.find("w:rPr", NS)
        if run_properties is not None:
            return copy.deepcopy(run_properties)
    return None


def _paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == _qn("w:t") or node.tag == _qn("w:delText"):
            parts.append(node.text or "")
        elif node.tag == _qn("w:tab"):
            parts.append("\t")
        elif node.tag == _qn("w:br"):
            parts.append("\n")
    return "".join(parts)


def _enable_track_revisions(settings_xml: bytes) -> bytes:
    root = ET.fromstring(settings_xml)
    if root.find("w:trackRevisions", NS) is None:
        root.append(ET.Element(_qn("w:trackRevisions")))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _build_min_alignment_map(source_paragraphs: list[str], target_paragraphs: list[str]) -> dict[int, int]:
    source_items = [_ParagraphItem(i, text.strip()) for i, text in enumerate(source_paragraphs) if text.strip()]
    target_items = [_ParagraphItem(i, text.strip()) for i, text in enumerate(target_paragraphs) if text.strip()]

    if not source_items or not target_items:
        return {}

    operations = _align_with_min_strategy(source_items, target_items)
    target_to_source: dict[int, int] = {}
    last_source_original = source_items[0].original_index

    for op, source_idx_group, target_idx_group in operations:
        if op in {"1:1", "1:2"} and source_idx_group:
            source_original_index = source_items[source_idx_group[0]].original_index
            last_source_original = source_original_index
            for target_idx in target_idx_group:
                target_original_index = target_items[target_idx].original_index
                target_to_source[target_original_index] = source_original_index
            continue

        if op == "0:1":
            for target_idx in target_idx_group:
                target_original_index = target_items[target_idx].original_index
                target_to_source[target_original_index] = last_source_original

    # Defensive fill for any unmapped non-empty target paragraphs.
    for item in target_items:
        target_to_source.setdefault(item.original_index, last_source_original)

    return target_to_source


def _align_with_min_strategy(
    source_items: list[_ParagraphItem],
    target_items: list[_ParagraphItem],
) -> list[tuple[str, tuple[int, ...], tuple[int, ...]]]:
    source_count = len(source_items)
    target_count = len(target_items)
    if source_count == 0 or target_count == 0:
        return []

    source_total_chars = max(1, sum(len(item.text) for item in source_items))
    target_total_chars = max(1, sum(len(item.text) for item in target_items))
    length_ratio = target_total_chars / source_total_chars

    inf = float("inf")
    dp = [[inf] * (target_count + 1) for _ in range(source_count + 1)]
    prev: list[list[tuple[int, int, str, int, int] | None]] = [
        [None] * (target_count + 1) for _ in range(source_count + 1)
    ]
    dp[0][0] = 0.0

    def relax(
        from_i: int,
        from_j: int,
        to_i: int,
        to_j: int,
        op: str,
        source_span: int,
        target_span: int,
        cost_delta: float,
    ) -> None:
        candidate = dp[from_i][from_j] + cost_delta
        if candidate < dp[to_i][to_j]:
            dp[to_i][to_j] = candidate
            prev[to_i][to_j] = (from_i, from_j, op, source_span, target_span)

    for i in range(source_count + 1):
        for j in range(target_count + 1):
            if not math.isfinite(dp[i][j]):
                continue

            if i < source_count and j < target_count:
                s_text = source_items[i].text
                t_text = target_items[j].text
                cost_11 = 1.0 - _cross_lingual_similarity(s_text, t_text, length_ratio)
                relax(i, j, i + 1, j + 1, "1:1", 1, 1, cost_11)

            if i < source_count and j + 1 < target_count:
                s_text = source_items[i].text
                t_join = f"{target_items[j].text} {target_items[j + 1].text}".strip()
                cost_12 = 1.0 - _cross_lingual_similarity(s_text, t_join, length_ratio) + 0.03
                relax(i, j, i + 1, j + 2, "1:2", 1, 2, cost_12)

            if i < source_count:
                relax(i, j, i + 1, j, "1:0", 1, 0, 0.68)
            if j < target_count:
                relax(i, j, i, j + 1, "0:1", 0, 1, 0.72)

    if not math.isfinite(dp[source_count][target_count]):
        # Should not happen with skip penalties enabled, but keep a safe fallback.
        ops: list[tuple[str, tuple[int, ...], tuple[int, ...]]] = []
        i = 0
        j = 0
        while i < source_count and j < target_count:
            ops.append(("1:1", (i,), (j,)))
            i += 1
            j += 1
        while j < target_count:
            ops.append(("0:1", tuple(), (j,)))
            j += 1
        return ops

    operations: list[tuple[str, tuple[int, ...], tuple[int, ...]]] = []
    i = source_count
    j = target_count
    while i > 0 or j > 0:
        step = prev[i][j]
        if step is None:
            break
        from_i, from_j, op, source_span, target_span = step
        source_indices = tuple(range(from_i, from_i + source_span))
        target_indices = tuple(range(from_j, from_j + target_span))
        operations.append((op, source_indices, target_indices))
        i, j = from_i, from_j

    operations.reverse()
    return operations


def _cross_lingual_similarity(source_text: str, target_text: str, length_ratio: float) -> float:
    source_len = len(source_text)
    target_len = len(target_text)
    expected_target_len = max(1.0, source_len * max(0.1, length_ratio))
    length_score = 1.0 - min(1.0, abs(target_len - expected_target_len) / (expected_target_len + 8.0))

    source_anchors = set(token.lower() for token in ANCHOR_TOKEN_PATTERN.findall(source_text))
    target_anchors = set(token.lower() for token in ANCHOR_TOKEN_PATTERN.findall(target_text))
    anchor_score = _jaccard_or_neutral(source_anchors, target_anchors)

    source_numbers = set(NUMBER_TOKEN_PATTERN.findall(source_text))
    target_numbers = set(NUMBER_TOKEN_PATTERN.findall(target_text))
    number_score = _jaccard_or_neutral(source_numbers, target_numbers)

    score = 0.72 * length_score + 0.20 * anchor_score + 0.08 * number_score
    return max(0.0, min(1.0, score))


def _jaccard_or_neutral(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 0.5
    if not left or not right:
        return 0.0
    union = left | right
    if not union:
        return 0.0
    return len(left & right) / len(union)


def _build_paragraph_prompt(format_prompt: str, source_text: str, target_text: str, paragraph_number: int) -> str:
    source_block = source_text.strip() or "(empty source paragraph)"
    return (
        f"{format_prompt.strip()}\n\n"
        f"Paragraph index: {paragraph_number}\n"
        "Review the target paragraph against the source paragraph.\n"
        "Return revised target paragraph only. Do not return explanation or labels.\n\n"
        f"[Source Paragraph]\n{source_block}\n\n"
        f"[Target Paragraph]\n{target_text.strip()}"
    )


def _sanitize_revision_output(text: str, fallback: str) -> str:
    value = (text or "").strip()
    if not value:
        return fallback

    if value.startswith("```"):
        value = re.sub(r"^```[\w-]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)

    value = re.sub(r"(?is)^revised(?:\s+paragraph|\s+target)?\s*:\s*", "", value).strip()
    value = value.replace("\r\n", "\n").replace("\r", "\n")

    lines = [line.strip() for line in value.split("\n") if line.strip()]
    if not lines:
        return fallback

    collapsed = " ".join(lines)
    # Defensive fallback: if model drifts into long analysis, keep original text.
    if len(fallback) > 0 and len(collapsed) > len(fallback) * 4:
        return fallback
    return collapsed


def _needs_xml_space_preserve(text: str) -> bool:
    return text.startswith(" ") or text.endswith(" ") or "  " in text


def _qn(name: str) -> str:
    prefix, local = name.split(":", 1)
    if prefix != "w":
        raise ValueError(f"Unsupported namespace prefix: {prefix}")
    return f"{{{W_NS}}}{local}"
