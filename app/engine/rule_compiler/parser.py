import re

from app.engine.rule_compiler.ast_models import (
    AllCondition,
    AnyCondition,
    ConditionNode,
    NotCondition,
)
from app.engine.rule_compiler.errors import RuleCompilationError
from app.engine.rule_compiler.phrase_mapper import parse_atomic_clause
from app.engine.rule_compiler.tokenizer import ProtectedText

MAX_NESTING_DEPTH = 5

_EMPTY_ALL_RE = re.compile(
    r"^all\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+are\s+met)?(?:,?\s*which\s+is\s+always\s+true)?$",
    re.IGNORECASE,
)
_EMPTY_ANY_RE = re.compile(
    r"^any(?:\s+one)?\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+is\s+met)?(?:,?\s*which\s+is\s+never\s+true)?$",
    re.IGNORECASE,
)
_NOT_PREFIX_RE = re.compile(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", re.IGNORECASE)

_ALL_LIST_PREFIX_RE = re.compile(
    r"^(?:all\s+of\s+(?:these|the\s+following)|both\s+of\s+these|"
    r"(?:\d+|two|three|four|five|six|seven|eight|nine|ten)\s+things(?:\s+come\s+together|\s+happen|\s+are\s+true)?)\s*:\s*(.+)$",
    re.IGNORECASE,
)
_ANY_LIST_PREFIX_RE = re.compile(
    r"^(?:any\s+one\s+of\s+(?:these|the\s+following)|any\s+of\s+(?:these|the\s+following)|"
    r"at\s+least\s+one\s+of\s+(?:these|the\s+following)|either\s+of\s+these)\s*:\s*(.+)$",
    re.IGNORECASE,
)


def parse_condition(
    text: str, protected: ProtectedText, depth: int = 0
) -> ConditionNode:
    """Recursively parse a condition clause into an executable ConditionNode AST."""
    if depth > MAX_NESTING_DEPTH:
        raise RuleCompilationError(
            f"Condition nesting exceeds maximum supported depth ({MAX_NESTING_DEPTH})"
        )

    c = text.strip().rstrip(".,;").strip()
    if not c:
        raise RuleCompilationError("Empty condition expression")

    # 1. Empty condition groups (§1.7)
    if _EMPTY_ALL_RE.match(c):
        return AllCondition(children=())
    if _EMPTY_ANY_RE.match(c):
        return AnyCondition(children=())

    # 2. Negation: "it is not the case that ..."
    m_not = _NOT_PREFIX_RE.match(c)
    if m_not:
        child = parse_condition(m_not.group(1), protected, depth + 1)
        return NotCondition(child=child)

    # 3. Explicit colon-introduced ALL / ANY lists
    m_all_list = _ALL_LIST_PREFIX_RE.match(c)
    if m_all_list:
        items = _split_spoken_list(m_all_list.group(1), conj="and")
        if not items:
            return AllCondition(children=())
        children = tuple(parse_condition(item, protected, depth + 1) for item in items)
        return AllCondition(children=children)

    m_any_list = _ANY_LIST_PREFIX_RE.match(c)
    if m_any_list:
        items = _split_spoken_list(m_any_list.group(1), conj="or")
        if not items:
            return AnyCondition(children=())
        children = tuple(parse_condition(item, protected, depth + 1) for item in items)
        return AnyCondition(children=children)

    # 4. Top-level binary/n-ary grouping (respecting nested "either ... or ...", "both ... and ...", parens)
    # 4a. Check if the ENTIRE clause is a single "either <A> or <B>" or "both <A> and <B>"
    either_parts = _try_split_outer_either(c)
    if either_parts is not None:
        return AnyCondition(
            children=tuple(parse_condition(p, protected, depth + 1) for p in either_parts)
        )

    both_parts = _try_split_outer_both(c)
    if both_parts is not None:
        return AllCondition(
            children=tuple(parse_condition(p, protected, depth + 1) for p in both_parts)
        )

    # 4b. Top-level AND / OR splitting outside nested groups & parentheses
    and_parts = _split_top_level_conjunction(c, "and")
    or_parts = _split_top_level_conjunction(c, "or")

    if len(and_parts) > 1 and len(or_parts) > 1:
        raise RuleCompilationError(
            f"Ambiguous ungrouped 'and'/'or' mix in condition: {protected.restore_all_in(c)!r}"
        )

    if len(and_parts) > 1:
        return AllCondition(
            children=tuple(parse_condition(p, protected, depth + 1) for p in and_parts)
        )

    if len(or_parts) > 1:
        return AnyCondition(
            children=tuple(parse_condition(p, protected, depth + 1) for p in or_parts)
        )

    # 5. Atomic leaf condition
    return parse_atomic_clause(c, protected)


def _split_spoken_list(text: str, *, conj: str) -> list[str]:
    """Split a colon-introduced spoken list while keeping nested either/both/parens intact."""
    parts: list[str] = []
    paren_depth = 0
    group_stack: list[str] = []
    last = 0
    i = 0
    n = len(text)
    conj_re = re.compile(
        rf"(?:,\s*and\s+on\s+top\s+of\s+both\s+of\s+those\s+|,\s*{conj}\s+|;\s*{conj}\s+|;\s*|,\s*)",
        re.IGNORECASE,
    )

    while i < n:
        ch = text[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue

        if paren_depth == 0:
            # Track nested "either ... or ..." and "both ... and ..."
            if _word_at(text, i, "either"):
                group_stack.append("either")
                i += 6
                continue
            if _word_at(text, i, "both") and not _phrase_at(text, i, "both of those"):
                group_stack.append("both")
                i += 4
                continue

            if group_stack:
                top = group_stack[-1]
                if top == "either" and _is_boolean_or_at(text, i):
                    group_stack.pop()
                    i += 2
                    continue
                if top == "both" and _word_at(text, i, "and"):
                    group_stack.pop()
                    i += 3
                    continue
            else:
                m = conj_re.match(text, i)
                if m and m.end() > i:
                    # Do not split inside ", ignoring case:" or ", which is ..."
                    rest_low = text[m.end() :].lower()
                    if rest_low.startswith(("ignoring case", "which is ")):
                        i = m.end()
                        continue
                    part = text[last:i].strip()
                    if part:
                        parts.append(part)
                    last = m.end()
                    i = m.end()
                    continue
        i += 1

    tail = text[last:].strip()
    if tail:
        parts.append(tail)
    return parts


def _try_split_outer_either(text: str) -> list[str] | None:
    if not re.match(r"^either\s+", text, re.IGNORECASE):
        return None
    inner = re.sub(r"^either\s+", "", text, flags=re.IGNORECASE).strip()
    # Ensure no top-level 'and' outside the either..or pair (e.g. "either A or B, and C")
    parts = _split_top_level_conjunction(inner, "or")
    if len(parts) < 2:
        return None
    # Verify there is no trailing ", and ..." after the last branch
    if len(_split_top_level_conjunction(text, "and")) > 1:
        return None
    return parts


def _try_split_outer_both(text: str) -> list[str] | None:
    if not re.match(r"^both\s+", text, re.IGNORECASE):
        return None
    if re.match(r"^both\s+of\s+", text, re.IGNORECASE):
        return None
    inner = re.sub(r"^both\s+", "", text, flags=re.IGNORECASE).strip()
    parts = _split_top_level_conjunction(inner, "and")
    if len(parts) < 2:
        return None
    if len(_split_top_level_conjunction(text, "or")) > 1:
        return None
    return parts


def _split_top_level_conjunction(text: str, conj: str) -> list[str]:
    """Split on top-level 'and' or 'or' outside parentheses, either/or, and both/and blocks."""
    parts: list[str] = []
    paren_depth = 0
    group_stack: list[str] = []
    last = 0
    i = 0
    n = len(text)

    if conj == "and":
        sep_re = re.compile(
            r"(?:,\s*and\s+on\s+top\s+of\s+both\s+of\s+those\s+|,\s*and\s+also\s+|,\s*and\s+|\s+and\s+)",
            re.IGNORECASE,
        )
    else:
        sep_re = re.compile(r"(?:,\s*or\s+|\s+or\s+)", re.IGNORECASE)

    while i < n:
        ch = text[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue

        if paren_depth == 0:
            if _word_at(text, i, "either"):
                group_stack.append("either")
                i += 6
                continue
            if _word_at(text, i, "both") and not _phrase_at(text, i, "both of those"):
                group_stack.append("both")
                i += 4
                continue

            if group_stack:
                top = group_stack[-1]
                if top == "either" and _is_boolean_or_at(text, i):
                    group_stack.pop()
                    i += 2
                    continue
                if top == "both" and _word_at(text, i, "and"):
                    group_stack.pop()
                    i += 3
                    continue
            else:
                m = sep_re.match(text, i)
                if m and m.end() > i:
                    if conj == "or":
                        # Guard against "or more", "or less", "missing or null", "null or missing"
                        after = text[m.end() :].lower()
                        before = text[:i].lower().rstrip()
                        if after.startswith(("more", "less")):
                            i = m.end()
                            continue
                        if (before.endswith("missing") and after.startswith("null")) or (
                            before.endswith("null") and after.startswith("missing")
                        ):
                            i = m.end()
                            continue
                        # Guard against "is one of A or B" / "contains any of ...: A or B"
                        if re.search(r"\b(?:is\s+one\s+of|is\s+none\s+of|contains\s+any\s+of)\b", before):
                            i = m.end()
                            continue
                    part = text[last:i].strip()
                    if part:
                        parts.append(part)
                    last = m.end()
                    i = m.end()
                    continue
        i += 1

    tail = text[last:].strip()
    if tail:
        parts.append(tail)
    return parts


def _word_at(text: str, idx: int, word: str) -> bool:
    end = idx + len(word)
    if text[idx:end].lower() != word:
        return False
    if idx > 0 and text[idx - 1].isalnum():
        return False
    if end < len(text) and text[end].isalnum():
        return False
    return True


def _phrase_at(text: str, idx: int, phrase: str) -> bool:
    return text[idx : idx + len(phrase)].lower() == phrase


def _is_boolean_or_at(text: str, idx: int) -> bool:
    if not _word_at(text, idx, "or"):
        return False
    after = text[idx + 2 :].lstrip().lower()
    if after.startswith(("more", "less")):
        return False
    before = text[:idx].rstrip().lower()
    if (before.endswith("missing") and after.startswith("null")) or (
        before.endswith("null") and after.startswith("missing")
    ):
        return False
    return True
