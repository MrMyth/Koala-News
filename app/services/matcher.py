"""Favorite words matching (TZ 7.4, 11.2-11.4).

Checks titles and available text of publications. Per-word options:
case sensitivity and whole-words-only. Scope: all sources or selected ones.
"""
from __future__ import annotations

import re
from functools import lru_cache
from re import _constants as sre_constants
from re import _parser as sre_parser

from app.utils.sanitize import strip_tags

MAX_REGEX_LENGTH = 250
_MAX_REGEX_REPEAT = 1000
_REPEAT_OPS = {
    sre_constants.MAX_REPEAT,
    sre_constants.MIN_REPEAT,
    getattr(sre_constants, "POSSESSIVE_REPEAT", -1),
}
_UNSAFE_OPS = {
    sre_constants.GROUPREF,
    sre_constants.ASSERT,
    sre_constants.ASSERT_NOT,
    getattr(sre_constants, "ATOMIC_GROUP", -1),
}


def _check_regex_tokens(tokens, *, repeats: list[int], final: bool = False) -> None:
    for index, (operation, argument) in enumerate(tokens):
        if operation in _UNSAFE_OPS:
            raise ValueError("unsafe regular expression")
        if operation in _REPEAT_OPS:
            _minimum, maximum, child = argument
            terminal = final and all(op == sre_constants.AT_END
                                     for op, _ in tokens[index + 1:])
            if (repeats or (maximum != sre_constants.MAXREPEAT
                            and maximum > _MAX_REGEX_REPEAT)
                    or (maximum == sre_constants.MAXREPEAT and not terminal)):
                raise ValueError("unsafe regular expression")
            repeats.append(1)
            _check_regex_tokens(child, repeats=repeats)
            continue
        if operation == sre_constants.SUBPATTERN:
            _check_regex_tokens(argument[-1], repeats=repeats)
        elif operation in {sre_constants.BRANCH, getattr(sre_constants, "GROUPREF_EXISTS", -1)}:
            raise ValueError("unsafe regular expression")


@lru_cache(maxsize=256)
def compile_safe_regex(pattern: str, flags: int = 0) -> re.Pattern:
    """Compile a bounded regex subset without nested or ambiguous repetition."""
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_REGEX_LENGTH:
        raise ValueError("invalid regular expression")
    _check_regex_tokens(sre_parser.parse(pattern, flags), repeats=[], final=True)
    return re.compile(pattern, flags)


def safe_regex_search(pattern: str, text: str, flags: int = 0) -> bool:
    try:
        return compile_safe_regex(pattern, flags).search(str(text)) is not None
    except (re.error, ValueError, OverflowError, RecursionError):
        return False


def _word_pattern(word: str, case_sensitive: bool, whole_word: bool) -> re.Pattern | None:
    body = re.escape(word)
    if whole_word:
        body = rf"(?<![\w]){body}(?![\w])"
    flags = 0 if case_sensitive else re.IGNORECASE | re.UNICODE
    try:
        return re.compile(body, flags)
    except re.error:
        return None


def match_favorite_words(title: str, summary: str, full_text: str,
                         source_id: int | None, words: list[dict]) -> tuple[bool, list[str]]:
    """Return (any match, list of matched word strings).

    ``words`` rows come from repo.list_words(): word/scope/case_sensitive/
    whole_word/source_ids.
    """
    if not words:
        return False, []
    fields = [text for text in (strip_tags(title), strip_tags(summary),
                                strip_tags(full_text)) if text]
    if not fields:
        return False, []

    matched: list[str] = []
    for w in words:
        if w.get("scope") == "selected":
            if source_id is None or int(source_id) not in {int(s) for s in w.get("source_ids", [])}:
                continue
        pattern = _word_pattern(w["word"], bool(w.get("case_sensitive")),
                                bool(w.get("whole_word")))
        if pattern is not None and any(pattern.search(field) for field in fields):
            matched.append(w["word"])
    return bool(matched), matched
