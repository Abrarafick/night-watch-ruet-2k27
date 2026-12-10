from dataclasses import dataclass
import re

from app.engine.rule_compiler.errors import RuleCompilationError

_QUOTED_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class ProtectedText:
    """Rule text with double-quoted string literals replaced by __STR_i__ placeholders."""

    text: str
    literals: tuple[str, ...]

    def restore(self, token: str) -> str:
        """Restore a single __STR_i__ token back to its exact unescaped string value."""
        match = re.fullmatch(r"__STR_(\d+)__", token.strip())
        if not match:
            raise RuleCompilationError(f"Expected string literal token, got: {token!r}")
        idx = int(match.group(1))
        if idx < 0 or idx >= len(self.literals):
            raise RuleCompilationError(f"String literal index out of range: {idx}")
        return self.literals[idx]

    def restore_all_in(self, fragment: str) -> str:
        def _repl(m: re.Match[str]) -> str:
            idx = int(m.group(1))
            return f'"{self.literals[idx]}"'

        return re.sub(r"__STR_(\d+)__", _repl, fragment)


def protect_quoted_literals(raw_text: str) -> ProtectedText:
    """Replace double-quoted strings with __STR_i__ tokens while preserving exact Unicode/Bangla."""
    literals: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        raw_inner = match.group(1)
        unescaped = raw_inner.replace('\\"', '"').replace("\\\\", "\\")
        idx = len(literals)
        literals.append(unescaped)
        return f"__STR_{idx}__"

    protected = _QUOTED_RE.sub(_repl, raw_text)
    if '"' in protected:
        raise RuleCompilationError("Unmatched double quote in rule text")

    # Normalize curly quotes / whitespace outside protected literals
    protected = protected.replace("\u2019", "'").replace("\u2018", "'")
    protected = re.sub(r"\s+", " ", protected).strip()
    return ProtectedText(text=protected, literals=tuple(literals))


def split_top_level(text: str, separator_pattern: str) -> list[str]:
    """Split text by regex pattern ONLY at parenthesis depth 0."""
    parts: list[str] = []
    depth = 0
    last_idx = 0
    i = 0
    n = len(text)
    compiled = re.compile(separator_pattern, re.IGNORECASE)

    while i < n:
        ch = text[i]
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0:
            m = compiled.match(text, i)
            if m and m.end() > i:
                parts.append(text[last_idx:i].strip())
                last_idx = m.end()
                i = m.end()
                continue
        i += 1

    parts.append(text[last_idx:].strip())
    return [p for p in parts if p]


def find_top_level(text: str, pattern: str) -> re.Match[str] | None:
    """Find first regex match at parenthesis depth 0."""
    depth = 0
    compiled = re.compile(pattern, re.IGNORECASE)
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            m = compiled.match(text, i)
            if m:
                return m
    return None
