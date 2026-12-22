"""Find and hide secrets in captured values.

This works on names and on repeats of what was found under them. It cannot recognise a secret by its
looks, so one that never appears beside a sensitive name is stored as it is.
"""

import json
import re
import unicodedata
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from steadyagent.encoding import REDACTED, Marker, Opaque, Pairs, RedactedText
from steadyagent.signals import is_from_signal_handler

REDACTED_TEXT = "[REDACTED]"
_MIN_REMEMBERED = 8
_LONG = 1000

# --- Names ---

_OTHER = r"[^\W\d_]+"
_WORD = re.compile(rf"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|{_OTHER}")
# `APIkey` is read as AP and Ikey above, so such names are also split wherever the case changes.
_CAPITALS_FIRST = re.compile("[A-Z]{2}[a-z]")
_SAME_CASE = re.compile(rf"[A-Z]+|[a-z]+|{_OTHER}")
# Sensitive only as the whole name. `authorization_status` and `first_pass` are ordinary.
_WHOLE = re.compile("pass|(?:http )?(?:proxy ?|x (?:[a-z]+ )*)?authorization")
# Sensitive as one of the words.
_WORDS = re.compile(
    "(?:bearer|cookie|credential|csrf|cvc|cvv|jwt|otp|passcode|passphrase|passwd|password|pwd"
    "|secret|xsrf)s?|token"
)
# Sensitive anywhere inside a word written without separators, such as `userpassword`.
_FRAGMENTS = re.compile(
    "password|passwd|passphrase|passkey|apikey|accesskey|secretkey|privatekey|credential|setcookie"
    "|connectionstring|(?:secret|token|pwd)$"
)
# Sensitive only next to each other.
_PAIRS = re.compile(
    r"\b(?:(?:access|account|api|auth|consumer|encryption|hmac|licen[cs]e|master|private|secret"
    r"|service|shared|signing|ssh|subscription) keys?"
    r"|(?:access|api|auth|bearer|refresh|secret) tokens|(?:auth|authorization) (?:code|headers?)"
    r"|connection string|pass (?:key|phrase|word))\b"
)
# Sensitive at the end of a name, however the name is split into words.
_ENDS = re.compile(
    "(?:anthropic|aws|azure|azurestorage|cohere|gemini|github|gitlab|google|groq|huggingface|mistral|openai"
    "|sendgrid|slack|stripe|twilio)keys?$|(?:admin|db|ftp|login|mail|root|smtp|user)pass$"
    "|(?:github|gitlab)pat$"
)
# A name that ends like this describes a secret, and one that starts like this counts model tokens.
_ABOUT = re.compile(
    "at|budget|consent|cost|counts?|details|enabled|endpoint|expired|expires|expiry|ids|in|index"
    "|len|length|limits?|logprobs?|names?|policy|price|rate|required|size|total|ttl|type|uri|url"
    "|usage|used|valid"
)
_MODEL_TOKEN = re.compile(
    r"\b(?:bos|cls|completion|eos|first|input|last|mask|max|min|num|output|pad|per|prompt|sep"
    r"|special|stop|total|unk) token\b"
)
_ASKS_FOR_AUTH = re.compile(r"\b(?:has|is|needs|no|requires?|uses?) auth$")


def is_sensitive_name(name: str) -> bool:
    """Whether values under this name are treated as secrets."""
    return _is_sensitive(name) if len(name) <= 100 else _is_sensitive.__wrapped__(name)


@lru_cache(maxsize=4096)
def _is_sensitive(name: str) -> bool:
    name = unicodedata.normalize("NFKC", name)
    if _are_sensitive(_WORD.findall(name)):
        return True
    return bool(_CAPITALS_FIRST.search(name)) and _are_sensitive(_SAME_CASE.findall(name))


def _are_sensitive(words: list[str]) -> bool:
    words = [word.lower() for word in words]
    if not words or _ABOUT.fullmatch(words[-1]):
        return False
    text = " ".join(words)
    if words[-1] == "auth":
        return not _ASKS_FOR_AUTH.search(text)
    if _WHOLE.fullmatch(text) or _PAIRS.search(text) or _ENDS.search("".join(words)):
        return True
    text = _MODEL_TOKEN.sub("", text)
    return any(_WORDS.fullmatch(word) or _FRAGMENTS.search(word) for word in text.split())


# --- Text ---

# Text without any of these cannot hold a sensitive name. A backslash-u may spell one in JSON.
_HINT = re.compile(
    r"pass|pwd|secret|token|key|auth|cookie|credential|csrf|xsrf|jwt|bearer|connection|otp|cvv|cvc"
    r"|github|gitlab"
    r"|\\u",
    re.I,
)
_NAME_IN_TEXT = re.compile(
    r"""(?<![A-Za-z0-9_\-])([A-Za-z_][A-Za-z0-9_\-]*)"""
    r"""(\\*["']?)[ \t]{0,4}(=>|[:=](?!=))[ \t]{0,4}"""
)
_QUOTE = re.compile(r"""[bruBRU]{0,2}(\\*)(["'])""")
_QUOTE_BEFORE = re.compile(r"""(\\*)(["'])\Z""")
_QUOTE_OR_END_OF_LINE = {quote: re.compile(rf"(?<!\\)(\\*){quote}|[\r\n]") for quote in "\"'"}
_ONE_VALUE = re.compile(
    r"""(?:(?:Bearer|Basic|Digest|Token|ApiKey|Negotiate)[ ]+)?[^\s&;,"'<>()\[\]{}\\]+""", re.I
)
_LINE = re.compile(r"[^\r\n]*")
# What may stand before `NAME=value` that has the line to itself, such as in a `.env` file.
_START_OF_LINE = re.compile(r"(?:\A|[\r\n])[ \t]{0,16}(?:(?:-|env|export|set)[ \t]{1,4})?\Z", re.I)
_WHOLE_LINE_NAME = re.compile("authorization|cookie", re.I)
# In `realm="x"` a quote after an equals sign opens a part, unless what follows shows it closes.
_QUOTED_PART = {
    quote: re.compile(
        rf"(?:(?<==)|(?<==[ \t])){quote}(?:[^\s,;)\]}}{quote}][^\r\n{quote}]*)?{quote}"
    )
    for quote in "\"'"
}
_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.S,
)
_AFTER_SCHEME = re.compile(r"(?:Bearer|Basic|Digest|Token|ApiKey|Negotiate)[ ]+(\S.*)", re.I | re.S)

_LABEL = re.compile(r"[\w.\-]{1,64}(?: [\w.\-]{1,64})?")
_HTTP_CREDENTIAL = re.compile("(?:proxy-)?authorization|(?:set-)?cookie|x-[a-z-]+", re.I)
_NAME_KEYS = frozenset(["name", "key", "header", "field", "k"])
_VALUE_KEYS = frozenset(["value", "values", "val", "v"])


def _closing_quote(text: str, start: int, slashes: str, quote: str, one_line: bool) -> int:
    """Find where text that opened with this quote ends: there, or where the line or text ends.

    A quote is itself part of the text if it has more backslashes than the opening one. The sum also
    holds for text that was escaped several times, where each level doubles the backslashes.
    """
    level = len(slashes)
    for match in _QUOTE_OR_END_OF_LINE[quote].finditer(text, start):
        if match[1] is None:
            if one_line:
                return match.start()
        elif (len(match[1]) - level) % (2 * (level + 1)) == 0:
            return match.end() - 1 - level
    return len(text)


def _end_of_line(text: str, start: int) -> int:
    line = _LINE.match(text, start)
    return line.end() if line else start


def _end_of_header(text: str, name_start: int, start: int) -> int:
    """Find the end of a header value: the end of the line, or of the quotes around the header."""
    around = _QUOTE_BEFORE.search(text, max(0, name_start - 16), name_start)
    if around is None:
        return _end_of_line(text, start)
    slashes, quote = around.groups()
    closing = _closing_quote(text, start, slashes, quote, one_line=True)
    while not slashes and (part := _QUOTED_PART[quote].match(text, closing)):
        closing = _closing_quote(text, part.end(), slashes, quote, one_line=True)
    return closing


def _named_spans(text: str) -> Iterator[tuple[int, int, bool]]:
    """Find values that follow a sensitive name: start, end, and whether they were in quotes."""
    done = 0
    for match in _NAME_IN_TEXT.finditer(text):
        name, name_quote, separator = match.groups()
        if match.start() < done or not is_sensitive_name(name):
            continue
        start, quoted = match.end(), False
        is_header = separator == ":" and not name_quote and _WHOLE_LINE_NAME.search(name)
        opening = None if is_header else _QUOTE.match(text, start)
        if is_header:
            done = _end_of_header(text, match.start(), start)
        elif opening is not None:
            start, quoted = opening.end(), True
            slashes, quote = opening.groups()
            done = _closing_quote(text, start, slashes, quote, one_line=False)
        elif _WHOLE_LINE_NAME.search(name) or (
            separator == "="
            and _START_OF_LINE.search(text, max(0, match.start() - 32), match.start())
        ):
            done = _end_of_line(text, start)
        else:
            value = _ONE_VALUE.match(text, start)
            done = value.end() if value else start
        if start < done and text[start:done] != REDACTED_TEXT:
            yield start, done, quoted


def _as_text(node: Any) -> str | None:
    if type(node) is Opaque:  # bytes
        node = node.content
    return node if type(node) is str else None


def _as_pair(node: Any) -> list[Any] | None:
    """The two items of a list or tuple whose first item is text, or None."""
    if type(node) is Opaque:
        node = node.content
    if type(node) is list and len(node) == 2 and _as_text(node[0]) is not None:
        return node
    return None


# --- Repeats ---


class Secrets:
    """The secrets seen so far in one run.

    Threads may share it without a lock: it is only added to, and copied in one step to be read.
    """

    def __init__(self) -> None:
        self._texts: set[str] = set()
        self._long_texts: set[str] = set()
        self._numbers: set[int] = set()
        # The lengths of the secrets that start with the same 8 characters.
        self._lengths: dict[str, set[int]] = {}

    def hide_named(self, node: Any) -> Any:
        """Replace and remember values under sensitive names. `node` comes from `copy_value`."""
        return _Walk(self).hide(node)

    def remember(self, node: Any) -> None:
        """Remember every text and number in a value that was found under a sensitive name."""
        kind = type(node)
        if kind is Opaque:
            self.remember(node.content)
        elif kind is dict or kind is list or kind is Pairs:
            for item in node.values() if kind is dict else node:
                self.remember(item)
        elif kind is int and abs(node) >= 10 ** (_MIN_REMEMBERED - 1):
            self._numbers.add(node)
            if node.bit_length() < 2000:  # Python refuses to write very long numbers as text
                self._add(str(node))
        elif kind is str and len(node) >= _MIN_REMEMBERED:
            self._remember_text(node)
            self._remember_text(node.strip())
            if after := _AFTER_SCHEME.fullmatch(node.strip()):
                self._remember_text(after[1])
            for start, end, _ in _named_spans(node):  # such as `token="..."` inside a header
                self._remember_text(node[start:end])

    def _remember_text(self, text: str) -> None:
        if len(text) < _MIN_REMEMBERED or text == REDACTED_TEXT or not text.strip():
            return
        # The text itself, and how it looks inside JSON that is part of a longer text.
        for form in (
            text,
            json.dumps(text)[1:-1],
            json.dumps(text, ensure_ascii=False)[1:-1],
            text.replace("/", "\\/"),
        ):
            self._add(form)
        if text.isascii() and text.isdecimal() and text[0] != "0" and len(text) < 600:
            self._numbers.add(int(text))

    def _add(self, text: str) -> None:
        if len(text) > _LONG:
            self._long_texts.add(text)
            return
        self._texts.add(text)
        self._lengths.setdefault(text[:_MIN_REMEMBERED], set()).add(len(text))

    def hide_remembered(self, node: Any, names: frozenset[str] = frozenset()) -> Any:
        """Replace every appearance of the secrets remembered so far.

        `names` are keys of the outermost dictionary that come from code, so they stay as they are.
        """
        if not self._texts and not self._long_texts and not self._numbers:
            return node
        return self._hide(node, names)

    def _hide(self, node: Any, names: frozenset[str] = frozenset()) -> Any:
        kind = type(node)
        if kind is str or kind is RedactedText:
            return self._hide_in_text(node)
        if kind is int:
            return REDACTED if node in self._numbers else node
        if kind is list:
            return [self._hide(item) for item in node]
        if kind is dict:
            hidden: dict[str, Any] = {}
            for key, item in node.items():
                new_key = key if key in names else self._hide_in_text(key)
                if new_key is not key or key in hidden:
                    new_key = _free_key(new_key, hidden, node)
                hidden[new_key] = self._hide(item)
            return hidden
        return node

    def _hide_in_text(self, text: str) -> Any:
        """Return the text itself, a text with parts replaced, or a marker if all is secret."""
        if len(text) < _MIN_REMEMBERED:
            return text
        # Searching for each secret is fastest for a few. Looking up each position costs the same
        # however many there are. The numbers are rough times in nanoseconds.
        if len(self._texts) * (60 + len(text) // 3) < 80 * len(text):
            spans = _search_each(self._texts, text)
        else:
            spans = self._look_up_positions(text)
        if len(text) > _LONG:
            spans += _search_each(self._long_texts, text)
        if not spans:
            return text
        whole = text in self._texts or text in self._long_texts
        return REDACTED if whole else _replace(text, spans)

    def _look_up_positions(self, text: str) -> list[tuple[int, int]]:
        size, known, spans = _MIN_REMEMBERED, self._lengths, []
        last = len(text) - size + 1
        for start in [at for at in range(last) if text[at : at + size] in known]:
            for length in tuple(known[text[start : start + size]]):
                if text[start : start + length] in self._texts:
                    spans.append((start, min(start + length, len(text))))
        return spans


def _search_each(secrets: set[str], text: str) -> list[tuple[int, int]]:
    spans = []
    for secret in tuple(secrets):
        start = text.find(secret)
        while start >= 0:
            # Go on from the last one that overlaps, or repeats such as "aaaa" take very long.
            last = text.rfind(secret, start, start + 2 * len(secret))
            spans.append((start, last + len(secret)))
            start = text.find(secret, last + 1)
    return spans


def _free_key(key: Any, taken: dict[str, Any], node: dict[str, Any]) -> str:
    """The key as text, with a number if hiding has made it the same as another one."""
    base = RedactedText(REDACTED_TEXT) if type(key) is Marker else key
    free, number = base, 2
    while free in taken or (free is not base and free in node):
        free = RedactedText(f"{base} ({number})")
        number += 1
    return free


def _replace(text: str, spans: list[tuple[int, int]]) -> RedactedText:
    """Replace the spans. Overlapping ones become one, so no part of either is left behind."""
    pieces, done, covered = [], 0, -1
    for start, end in sorted(spans):
        if start >= covered:
            pieces += [text[done:start], REDACTED_TEXT]
        covered = done = max(covered, end)
    return RedactedText("".join([*pieces, text[done:]]))


# --- Values ---


class _Walk:
    """One pass over one value, counting what it hides."""

    def __init__(self, secrets: Secrets) -> None:
        self._secrets = secrets
        self._hidden = 0

    def hide(self, node: Any) -> Any:
        kind = type(node)
        if kind is str:
            return self._hide_in_text(node)
        if kind is RedactedText:
            return RedactedText(self._hide_in_text(str(node)))
        if kind is Opaque:
            self.hide(node.content)  # only to remember what is in there
            return node.marker
        if kind is list or kind is Pairs:
            return self._hide_in_list(node)
        if kind is dict:
            return self._hide_in_dict(node)
        return node

    def _hide_in_list(self, node: list[Any]) -> list[Any]:
        # Two items alone, as in `"required": ["token", "customer_id"]`, are not a name and a value.
        if type(node) is Pairs or (node and all(_as_pair(item) is not None for item in node)):
            return [self._hide_pair(item) for item in node]
        pair = _as_pair(node)
        if pair and _HTTP_CREDENTIAL.fullmatch(str(_as_text(pair[0]))):
            hidden: list[Any] = self._hide_pair(node)
            return hidden
        return [self.hide(item) for item in node]

    def _hide_pair(self, node: Any) -> Any:
        pair = _as_pair(node)
        if pair is None or not self._names_a_secret(pair[0]):
            return self.hide(node)
        value = self._catch(pair[1])
        return node.marker if type(node) is Opaque else [self.hide(pair[0]), value]

    def _names_a_secret(self, node: Any) -> bool:
        name = _as_text(node)
        return name is not None and bool(_LABEL.fullmatch(name)) and is_sensitive_name(name)

    def _catch(self, node: Any) -> Marker:
        self._secrets.remember(node)
        self._hidden += 1
        return REDACTED

    def _hide_in_dict(self, node: dict[str, Any]) -> dict[str, Any]:
        named = False
        for key, item in node.items():
            if len(key) <= 6 and key.lower() in _NAME_KEYS:
                named = named or self._names_a_secret(item)
        hidden: dict[str, Any] = {}
        for key, item in node.items():
            caught = is_sensitive_name(key) or (named and key.lower() in _VALUE_KEYS)
            new_key = self._hide_in_text(key)
            if new_key is not key or key in hidden:
                new_key = _free_key(new_key, hidden, node)
            hidden[new_key] = self._catch(item) if caught else self.hide(item)
        return hidden

    def _hide_in_text(self, text: str) -> str:
        # Most text is short and has no name and value in it. This check is much faster than _HINT.
        if (
            ":" not in text
            and "=" not in text
            and "[" not in text
            and "\\" not in text
            and "PRIVATE KEY" not in text
        ):
            return text
        if not _HINT.search(text):
            return text
        json_text = text.lstrip("\ufeff \t\r\n")
        if json_text[:1] in ("{", "[", '"'):
            before = self._hidden
            try:
                hidden = self.hide(self._read_json(json_text))
            except (ValueError, RecursionError) as error:
                if is_from_signal_handler(error):
                    raise
                # Not JSON after all, or too deep to read: search it as text.
            else:
                if self._hidden == before:
                    return text
                written = json.dumps(hidden, default=lambda _: REDACTED_TEXT, ensure_ascii=False)
                return RedactedText(written)
        return self._hide_named_parts(text)

    def _read_json(self, text: str) -> Any:
        try:
            return json.loads(text, object_pairs_hook=self._catch_repeats)
        except ValueError as error:
            if isinstance(error, json.JSONDecodeError) or is_from_signal_handler(error):
                raise
            # A number with more digits than Python converts. Read numbers as text instead.
            return json.loads(text, object_pairs_hook=self._catch_repeats, parse_int=str)

    def _catch_repeats(self, pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        """Build an object as `json` does, but first look for secrets in items it will drop."""
        result = dict(pairs)
        if len(result) < len(pairs):
            for key, item in pairs:
                if result[key] is not item:  # the caller looks at those that stay
                    self.hide({key: item})
        return result

    def _hide_named_parts(self, text: str) -> str:
        spans = [match.span() for match in _KEY_BLOCK.finditer(text)]
        for start, end in spans:
            self._secrets.remember(text[start:end])
        for start, end, quoted in _named_spans(text):
            # In `password=x&user=y` or `password=x # note`, the secret alone may come back later.
            first = None if quoted else _ONE_VALUE.match(text, start, end)
            for value in {text[start:end], first[0] if first else ""}:
                # Prose such as "password: required" must not hide that word in the rest of the run.
                if quoted or not value.isalpha():
                    self._secrets.remember(value)
            spans.append((start, end))
        if not spans:
            return text
        self._hidden += len(spans)
        return _replace(text, spans)
