"""Immediate save for explicitly marked memory notes.

Users can prefix a message with ``remember:`` or ``記憶：`` to ask for a
note to be kept. Historically those markers were only collected as
candidates that a human had to approve with ``:sessions approve``; the
agent-managed memory design saves them immediately at write time
instead. This module is the fallback path for models that do not call
the memory tools reliably: detection happens when the message is
written to the session store, the save goes through the same checked
save path as the tools, and re-writes of the same history cannot save
the same marker twice (nor resurrect it after it was forgotten),
because the save is keyed by a content-derived ``source_id``.

Plain-language requests at the very start of a message count as a
marker too: an imperative "remember" phrase followed by a separator
(``覚えておいて、…``, ``覚えて：…``, ``remember that …``). The phrase
must be followed by a separator so a question such as ``覚えてる？``
does not match, and a note ending in a question mark is not saved.
The phrases are matched in every language listed below whatever the
UI locale, since users often type in a language other than the UI's.
Only English and Japanese are listed, the same languages as the
string markers; other languages rely on the agent's memory tools.

Japanese word order puts the verb last, so a Japanese request also
comes in a sentence-final shape: ``…を覚えておいて`` keeps the text
before the ``を`` the verb takes. That shape is judged with the
Janome morphological analyzer rather than string patterns: the
closing sentence of the message must end in a request form of
覚える / 記憶する (a テ-form chain, with optional おく, ください
and ね) or in the 〜ないで form of 忘れる, and the note is the text
before the governing ``を`` in that sentence. Plain statements
(``…を覚える``), questions, and the テ-form of 忘れる — asking for
the note to be forgotten, the opposite request — never match, and
an imperative followed by another sentence is a mention in passing.
The message is judged as a whole: sentences are split under one
delimiter rule (punctuation inside a closed quotation, bracket or
code span never closes a sentence, and a delimiter that never
closes fails the whole message, so a cut-off fragment is never
saved), and when the request sentence only points at what was just
said (``これを覚えておいて``) the preceding sentences, joined
together, are the note. Brackets count by their Unicode
punctuation category — any opening punctuation opens and any
closing punctuation closes it — never by an enumerated list of
pairs, and the pointing judgement is structural too: the note must
be a bare noun phrase carrying a demonstrative, judged from the
Janome part-of-speech shapes rather than a list of content-free
words. The analyzer only runs on a closing sentence that contains
one of the three verbs, so ordinary messages never pay for it.

Opt out with ``UAGENT_MEMORY_MARKER=0`` (or the master
``UAGENT_MEMORY=0``). Under the local identity the note lands in the
legacy unscoped store; non-local Web turns are fenced off from that
store the same way the legacy memory API is, but an authenticated
principal in a private Web session saves into their own scoped
personal memory instead.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

try:
    from janome.tokenizer import Tokenizer as _JanomeTokenizer
except Exception:  # janome ships in an optional extra; degrade quietly.
    _JanomeTokenizer = None  # type: ignore[assignment]

from ..env_utils import env_get

_MARKER_PREFIXES = ("remember:", "記憶：", "記憶:")

# Plain-language "remember" requests, by language. Each phrase only
# counts at the start of a message and when a separator follows it.
# Longer phrases come first so the longest match wins. Matching does
# not depend on the UI locale. To add a language, add its imperative
# forms here with tests; keep them unambiguous requests to remember,
# never forms that also read as questions ("do you remember").
_NATURAL_PHRASES: dict[str, tuple[str, ...]] = {
    "ja": (
        "覚えておいてください",
        "覚えておいてほしい",
        "覚えておいてね",
        "覚えておいて",
        "覚えといてね",
        "覚えといて",
        "覚えてください",
        "覚えてね",
        "覚えて",
    ),
    "en": (
        # Not a bare "please remember": a message like
        # "please remember: …" keeps its existing no-marker meaning.
        "please remember that",
        "remember that",
    ),
}
_NATURAL_SEPARATORS = ("、", "，", ",", "：", ":", " ", "\u3000")
_QUESTION_ENDINGS = ("?", "？")


def _natural_phrases() -> list[str]:
    phrases = [p for group in _NATURAL_PHRASES.values() for p in group]
    return sorted(phrases, key=len, reverse=True)


def _extract_natural_phrase(text: str) -> str | None:
    lowered = text.lower()
    for phrase in _natural_phrases():
        if not lowered.startswith(phrase):
            continue
        rest = text[len(phrase) :]
        if not rest or not rest.startswith(_NATURAL_SEPARATORS):
            return None
        value = rest.lstrip("".join(_NATURAL_SEPARATORS)).strip()
        if not value or value.endswith(_QUESTION_ENDINGS):
            return None
        return value
    return None


# Sentence-final Japanese requests, judged by Janome token shapes.
# The tokenizer is built once, on the first closing sentence that
# contains one of the target verbs; janome itself is imported at the
# top of this module like any other declared dependency.
_janome_tokenizer: Any = None
# Sentence splitting follows one delimiter rule for every kind of
# quotation, bracket and code span: punctuation inside a delimiter
# that closes never ends a sentence, and a delimiter that never
# closes fails the whole message (see _split_sentences). The
# delimiters come in two mechanical shapes only — pairs with
# distinct open and close characters, and toggles that open and
# close with the same character (the ASCII double quote and the
# Markdown backtick). The pairs are recognised structurally, by
# Unicode punctuation category: any character in category Ps
# (opening punctuation) opens a pair and any in Pe (closing
# punctuation) closes the innermost open one, so 「」, 『』, （）,
# (), [], 【】, 〈〉 and every other bracket kind follow the same
# rule with no enumerated list of pairs to fall behind. Fullwidth
# punctuation and newlines (the regex below) close a sentence
# outside any delimiter, and ASCII ? / ! close one only when
# followed by a space or the end of the text — inside a URL
# (``.../?q=python``) or another literal run (``a?b``) they are
# part of the content, not a boundary. Splitting at any of those
# places would silently truncate or corrupt the note.
_SENTENCE_SPLIT_RE = re.compile(r"[。！？\n]")
_SENTENCE_FINAL_CANDIDATES = ("覚え", "記憶", "忘れ")


def _is_open_punct(ch: str) -> bool:
    """Whether ``ch`` is opening punctuation (Unicode category Ps)."""
    return unicodedata.category(ch) == "Ps"


def _is_close_punct(ch: str) -> bool:
    """Whether ``ch`` is closing punctuation (Unicode category Pe)."""
    return unicodedata.category(ch) == "Pe"


# Toggle delimiters open and close with the same character, so the
# scans below toggle them on the stack instead of pairing them by
# category: one met while it is on top of the stack closes it, any
# other one opens it.
_TOGGLE_DELIMITERS = frozenset({'"', "`"})
# Notes that only point at earlier context (``これを覚えておいて``)
# carry no content of their own: saving the fragment itself would
# pin a meaningless text forever. When the message holds the
# content in its earlier sentences, those sentences joined together
# are the note instead (see _joined_preceding_note); with nothing
# before the request, the fragment is left to the agent's memory
# tools, which can resolve what the demonstrative refers to. The
# judgement is structural, not a list of content words: the note
# must be a bare noun phrase — nouns and noun-phrase particles
# only, with no verb, adjective or adverb and no clause particle —
# and at least one of its words must be a demonstrative. A noun
# phrase with no demonstrative is an ordinary note (``会議の日程``),
# and so is a clause: ``この店は月曜休み`` states something, and
# the topic particle は gives its clause shape away, so it is kept.
# The demonstratives are the closed こそあど series. Janome tags
# demonstrative and personal pronouns alike as 名詞・代名詞 (これ
# and 私 share the tag), so the class is recognised by base form:
# the pronoun series (これ, そこ, こちら, ...) and the adnominal
# series (この, その, あの, どの, ...).
_DEMONSTRATIVE_PRONOUNS = frozenset(
    {
        "これ",
        "それ",
        "あれ",
        "どれ",
        "これら",
        "それら",
        "あれら",
        "ここ",
        "そこ",
        "あそこ",
        "どこ",
        "こちら",
        "そちら",
        "あちら",
        "どちら",
        "こっち",
        "そっち",
        "あっち",
        "どっち",
        "こいつ",
        "そいつ",
        "あいつ",
        "どいつ",
    }
)
_DEMONSTRATIVE_ADNOMINALS = frozenset(
    {"この", "その", "あの", "どの", "こんな", "そんな", "あんな", "どんな"}
)
# Particles that can appear inside a bare noun phrase: の links a
# modifier to the head noun, と and や list items side by side,
# and も, まで and だけ attach to the phrase itself. Any other
# particle (は, が, に, を, から, ...) marks a clause instead.
_NP_PARTICLES = frozenset({"の", "と", "や", "も", "まで", "だけ"})
# Token kinds that carry no content of their own: auxiliaries,
# symbols, conjunctions and prefixes only glue the content words
# together (``じゃあこれ``, ``、これ``). Particles are judged
# separately, against _NP_PARTICLES.
_NON_CONTENT_POS = frozenset(
    {"助動詞", "記号", "接続詞", "感動詞", "接頭詞", "フィラー"}
)


def _is_demonstrative(token: Any) -> bool:
    """Whether the token is a こそあど demonstrative.

    See the comment above ``_DEMONSTRATIVE_PRONOUNS``: the class is
    a closed grammatical series, recognised by base form because
    the part of speech alone does not separate これ from 私.
    """
    parts = _pos_parts(token)
    base = _base_form(token) or _surface(token)
    if len(parts) > 1 and parts[0] == "名詞" and parts[1] == "代名詞":
        return base in _DEMONSTRATIVE_PRONOUNS
    if parts[0] == "連体詞":
        return base in _DEMONSTRATIVE_ADNOMINALS
    return False


def _is_reference_only_note(note_tokens: list[Any]) -> bool:
    """Whether the note is only a demonstrative noun phrase.

    See the comment above ``_DEMONSTRATIVE_PRONOUNS``. At least one
    content word must be present; a note with none is handled by the
    empty-note check in the caller.
    """
    saw_content = False
    saw_demonstrative = False
    for token in note_tokens:
        parts = _pos_parts(token)
        if not parts:
            continue
        if parts[0] == "助詞":
            if _surface(token) not in _NP_PARTICLES:
                return False
            continue
        if parts[0] in _NON_CONTENT_POS:
            continue
        saw_content = True
        if _is_demonstrative(token):
            saw_demonstrative = True
            continue
        if parts[0] == "名詞":
            continue
        return False
    return saw_content and saw_demonstrative


def _split_sentences(body: str) -> tuple[list[str], bool]:
    """Split ``body`` into sentences under the one delimiter rule.

    A sentence boundary only counts while no delimiter is open, so
    punctuation inside a quotation (``「何時？」という質問を…``),
    a bracket, an ASCII double quote (``"Hello! world"を…``) or a
    Markdown code span (```` `Hello! world`を… ````) never cuts a
    sentence in two, whatever the delimiter kind. Each sentence
    keeps its closing punctuation. The second return value is False
    when a delimiter is still open at the end of the text: a note
    cut out of such a message could be a broken fragment, so the
    caller saves nothing. See the comment above _SENTENCE_SPLIT_RE
    for the ASCII ? / ! rule.
    """
    sentences: list[str] = []
    stack: list[str] = []
    start = 0
    for idx, ch in enumerate(body):
        if ch in _TOGGLE_DELIMITERS:
            if stack and stack[-1] == ch:
                stack.pop()
            else:
                stack.append(ch)
        elif _is_open_punct(ch):
            stack.append(ch)
        elif _is_close_punct(ch):
            if stack and _is_open_punct(stack[-1]):
                stack.pop()
        elif not stack and _SENTENCE_SPLIT_RE.match(ch):
            sentences.append(body[start : idx + 1])
            start = idx + 1
        elif (
            not stack
            and ch in "!?"
            and (idx + 1 == len(body) or body[idx + 1].isspace())
        ):
            sentences.append(body[start : idx + 1])
            start = idx + 1
    sentences.append(body[start:])
    return sentences, not stack


def _delimiters_balanced(text: str) -> bool:
    """Whether every delimiter in ``text`` opens and closes in order.

    The same one rule as _split_sentences: paired brackets must
    nest, and the toggle delimiters (ASCII double quote, backtick)
    must pair up. A closer that matches nothing makes the text
    unbalanced, where the sentence scan merely treats it as
    content; a note is only pinned when it is balanced.
    """
    stack: list[str] = []
    for ch in text:
        if ch in _TOGGLE_DELIMITERS:
            if stack and stack[-1] == ch:
                stack.pop()
            else:
                stack.append(ch)
        elif _is_open_punct(ch):
            stack.append(ch)
        elif _is_close_punct(ch):
            if not stack or not _is_open_punct(stack[-1]):
                return False
            stack.pop()
    return not stack


def _sentence_final_tokenizer() -> Any | None:
    """Return the shared Janome tokenizer, or None when unavailable.

    An install without the extra that carries janome simply never
    matches the sentence-final shape; the leading markers above do
    not depend on it.
    """
    global _janome_tokenizer
    if _JanomeTokenizer is None:
        return None
    if _janome_tokenizer is None:
        _janome_tokenizer = _JanomeTokenizer()
    return _janome_tokenizer


def _pos_parts(token: Any) -> list[str]:
    return str(getattr(token, "part_of_speech", "") or "").split(",")


def _base_form(token: Any) -> str:
    return str(getattr(token, "base_form", "") or "")


def _surface(token: Any) -> str:
    return str(getattr(token, "surface", "") or "")


def _is_te_particle(token: Any) -> bool:
    parts = _pos_parts(token)
    return (
        len(parts) > 1
        and parts[0] == "助詞"
        and parts[1] == "接続助詞"
        and _surface(token) == "て"
    )


def _is_ne_particle(token: Any) -> bool:
    parts = _pos_parts(token)
    return (
        len(parts) > 1
        and parts[0] == "助詞"
        and parts[1] == "終助詞"
        and _surface(token) == "ね"
    )


def _infl_form(token: Any) -> str:
    return str(getattr(token, "infl_form", "") or "")


def _skip_polite_tail(tokens: list[Any], idx: int) -> int:
    """Skip an optional ください and an optional closing ね.

    ください is the imperative (命令ｉ) of くださる; the same base
    form in its 基本形 (``覚えてくださる``) is a plain statement
    about what someone does, not a request, so only the imperative
    conjugation counts.
    """
    if (
        idx < len(tokens)
        and _base_form(tokens[idx]) == "くださる"
        and _infl_form(tokens[idx]) == "命令ｉ"
    ):
        idx += 1
    if idx < len(tokens) and _is_ne_particle(tokens[idx]):
        idx += 1
    return idx


def _te_request_end(tokens: list[Any], stem: int) -> bool:
    """Whether ``tokens[stem:]`` is a closed テ-form request chain.

    Grammar: stem (連用形) て [ おく て ] [ください] [ね], and
    nothing after that; the contracted ておく appears as stem とく て
    (覚えといて) instead. Any other tail — いる (progressive), ます
    (polite statement), ほしい (desiderative), a dictionary-form
    おく, another clause — makes the sentence a statement or a
    different construction, not a closing request.
    """
    if str(getattr(tokens[stem], "infl_form", "") or "") != "連用形":
        return False
    idx = stem + 1
    if (
        idx < len(tokens)
        and _pos_parts(tokens[idx])[0] == "動詞"
        and _base_form(tokens[idx]) == "とく"
    ):
        idx += 1
        if idx >= len(tokens) or not _is_te_particle(tokens[idx]):
            return False
        idx += 1
        return _skip_polite_tail(tokens, idx) == len(tokens)
    if idx >= len(tokens) or not _is_te_particle(tokens[idx]):
        return False
    idx += 1
    if (
        idx < len(tokens)
        and _pos_parts(tokens[idx])[0] == "動詞"
        and _base_form(tokens[idx]) == "おく"
    ):
        idx += 1
        if idx >= len(tokens) or not _is_te_particle(tokens[idx]):
            return False
        idx += 1
    return _skip_polite_tail(tokens, idx) == len(tokens)


def _naide_request_end(tokens: list[Any], stem: int) -> bool:
    """Whether ``tokens[stem:]`` is the 〜ないで request of 忘れる.

    Grammar: stem (未然形) ない で [ください] [ね], and nothing
    after that. Only this negative form counts for 忘れる: its
    テ-form asks for the note to be forgotten, the opposite of a
    save request.
    """
    if str(getattr(tokens[stem], "infl_form", "") or "") != "未然形":
        return False
    idx = stem + 1
    if idx >= len(tokens) or _base_form(tokens[idx]) != "ない":
        return False
    idx += 1
    if idx >= len(tokens):
        return False
    parts = _pos_parts(tokens[idx])
    if not (parts[0] == "助詞" and _surface(tokens[idx]) == "で"):
        return False
    idx += 1
    return _skip_polite_tail(tokens, idx) == len(tokens)


def _sentence_final_verbs(tokens: list[Any]) -> list[tuple[int, int, bool]]:
    """Target-verb occurrences as (verb start, stem index, is ないで).

    記憶する tokenizes as a サ変接続 noun plus する, so its verb
    start is the noun and its stem is the する token after it.
    """
    found: list[tuple[int, int, bool]] = []
    for idx, token in enumerate(tokens):
        parts = _pos_parts(token)
        base = _base_form(token)
        if parts[0] == "動詞" and base == "覚える":
            found.append((idx, idx, False))
        elif parts[0] == "動詞" and base == "忘れる":
            found.append((idx, idx, True))
        elif (
            parts[0] == "名詞"
            and len(parts) > 1
            and parts[1] == "サ変接続"
            and base == "記憶"
            and idx + 1 < len(tokens)
            and _pos_parts(tokens[idx + 1])[0] == "動詞"
            and _base_form(tokens[idx + 1]) == "する"
        ):
            found.append((idx, idx + 1, False))
    return found


def _governing_wo(tokens: list[Any], verb_start: int) -> int | None:
    """Return the index of the を the verb at ``verb_start`` takes.

    The governing を is the last case-particle を before the verb.
    Another verb between that を and this verb means the を belongs
    to the other verb's clause instead (鍵をかけたか覚えておいて
    keeps nothing: the 覚えておいて there has no object), so the
    sentence does not match. A content word (a noun, adjective or
    prenoun) between the を and the verb means the request carries a
    complement the note would lose (私の誕生日を5月3日と覚えておいて
    would keep only 私の誕生日), so that shape does not match either;
    the agent's memory tools can save the full statement. Manner
    adverbs and particles carry no content of their own and may
    intervene (パスワードをしっかり覚えておいて).
    """
    wo: int | None = None
    for idx in range(verb_start - 1, -1, -1):
        parts = _pos_parts(tokens[idx])
        if (
            len(parts) > 1
            and parts[0] == "助詞"
            and parts[1] == "格助詞"
            and _surface(tokens[idx]) == "を"
        ):
            wo = idx
            break
    if wo is None:
        return None
    for token in tokens[wo + 1 : verb_start]:
        if _pos_parts(token)[0] in ("動詞", "名詞", "形容詞", "連体詞"):
            return None
    return wo


def _joined_preceding_note(sentences: list[str], tokenizer: Any) -> str | None:
    """Join the sentences before the request sentence into a note.

    Used when the request sentence only points at what was just
    said (``住所は大阪だよ。これを覚えておいて``): the content is
    the preceding text itself, so the sentences before the request
    are kept as the note. The sentences are concatenated untouched
    — the note is the original text before the request sentence,
    so line breaks and spacing inside it survive as written and
    only the outer whitespace is trimmed; trimming each sentence
    first would fuse the text across the breaks and change the
    content (a phone number split over two lines would lose the
    break and read as a different number). The joined text goes
    through the same screens as a note taken from the request
    sentence — it must carry real content of its own (a chain of
    pointing sentences is still not a note), must not end in a
    question, and its delimiters must pair up.
    """
    joined = "".join(sentences).strip()
    if joined.endswith("。"):
        joined = joined[:-1].strip()
    if not joined or joined.endswith(_QUESTION_ENDINGS):
        return None
    if not _delimiters_balanced(joined):
        return None
    try:
        tokens = list(tokenizer.tokenize(joined))
    except Exception:
        return None
    if _is_reference_only_note(tokens):
        return None
    return joined


def _extract_sentence_final_phrase(text: str) -> str | None:
    """Return the note of a sentence-final Japanese request, or None.

    The message is judged as a whole: it is split into sentences
    under the one delimiter rule, the request form must close the
    last sentence (an imperative followed by another sentence never
    counts), and a request that only points at the preceding
    sentences keeps those sentences, joined, as its note. See the
    module docstring for the shapes that match.
    """
    body = text.strip()
    if not body or body.endswith(_QUESTION_ENDINGS + ("！", "!")):
        return None
    if body.endswith("。"):
        body = body[:-1]
    sentences, delimiters_closed = _split_sentences(body)
    if not delimiters_closed:
        # A delimiter that never closes makes every cut unreliable:
        # the apparent note could be the tail of a quotation or a
        # code span, so nothing is saved.
        return None
    sentence = sentences[-1].strip()
    if not sentence or not any(
        candidate in sentence for candidate in _SENTENCE_FINAL_CANDIDATES
    ):
        return None
    tokenizer = _sentence_final_tokenizer()
    if tokenizer is None:
        return None
    try:
        tokens = list(tokenizer.tokenize(sentence))
    except Exception:
        return None
    for start, stem, is_naide in _sentence_final_verbs(tokens):
        matched = (
            _naide_request_end(tokens, stem)
            if is_naide
            else _te_request_end(tokens, stem)
        )
        if not matched:
            continue
        wo = _governing_wo(tokens, start)
        if wo is None:
            return None
        note_tokens = tokens[:wo]
        note = "".join(_surface(token) for token in note_tokens).strip()
        if not note or note.endswith(_QUESTION_ENDINGS):
            return None
        if not _delimiters_balanced(note):
            # A note whose delimiters do not pair up was cut out of
            # a larger quotation: not a note worth pinning.
            return None
        if not _is_reference_only_note(note_tokens):
            return note
        # The request only points at what was said before it, so
        # the preceding sentences, joined, are the content.
        return _joined_preceding_note(sentences[:-1], tokenizer)
    return None


def extract_memory_marker(
    content: str, *, include_sentence_final: bool = True
) -> str | None:
    """Return the note text after a leading memory marker, or None.

    A string marker (``remember:``) or a plain-language request at the
    start of the message (``覚えておいて、…``) both count, and so does
    a Japanese sentence-final request (``…を覚えておいて``); see the
    module docstring for the matching rules.
    ``include_sentence_final=False`` skips only the sentence-final
    shape: history replays use it, because a sentence-final request
    written before this shape existed was never saved at write time,
    so a re-scan must not save it (or a paraphrase the user has since
    forgotten) long after the fact.
    """
    text = str(content or "")
    lowered = text.lower()
    for prefix in _MARKER_PREFIXES:
        if lowered.startswith(prefix):
            value = text[len(prefix) :].strip()
            return value or None
    note = _extract_natural_phrase(text)
    if note is not None:
        return note
    if not include_sentence_final:
        return None
    return _extract_sentence_final_phrase(text)


def marker_enabled() -> bool:
    """Whether the string-marker fallback is active."""
    master = (env_get("UAGENT_MEMORY") or "").strip().lower()
    if master in ("0", "false", "no", "off"):
        return False
    value = (env_get("UAGENT_MEMORY_MARKER") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def marker_source_id(note: str) -> str:
    """Stable origin id for one marked note (content-derived)."""
    digest = hashlib.sha256(str(note).encode("utf-8")).hexdigest()
    return f"marker:{digest}"


def _local_identity_turn() -> bool:
    """Whether the current turn runs under the local identity.

    Marker saves land in the legacy (unscoped) memory store, whose owner
    resolves to the server's OS login, and the Web memory API fences
    that store to local mode (``_legacy_local_only``). The marker
    fallback keeps the same boundary: it fires only when there is no
    turn context (plain local entry points) or the turn's identity is
    the local one. Non-local Web identities (token, OIDC, browser
    guests) never write local memory as a side effect of message
    logging; private-session principals use their scoped store
    instead (see :func:`_save_scoped_marker`).
    """
    try:
        from .identity_context import current_turn_is_local

        return current_turn_is_local()
    except Exception:
        return True


def save_memory_marker(
    content: str, *, allow_scoped: bool = True, replay: bool = False
) -> dict[str, Any] | None:
    """Save the marked note in ``content`` immediately, if it has a marker.

    Returns the save result dict when a marker was present (saved or
    not), or None when the message carries no marker or the fallback is
    disabled. Never raises: the marker path must not break message
    logging. ``allow_scoped=False`` (history rewrites) suppresses the
    scoped save: the scoped store forgets by hard deletion, so a
    rewrite re-scan could otherwise resurrect a forgotten scoped note.
    ``replay=True`` (also history rewrites) applies the forget boundary
    to the local save: a re-scanned marker is not fresh intent, so a
    note the user has since forgotten stays forgotten even when the
    marker itself was only ever a duplicate of a background save. The
    sentence-final shape is skipped entirely on replay (see
    :func:`extract_memory_marker`).
    """
    if not marker_enabled():
        return None
    note = extract_memory_marker(content, include_sentence_final=not replay)
    if note is None:
        return None
    if not _local_identity_turn():
        if not allow_scoped:
            return None
        return _save_scoped_marker(note)
    try:
        from ..tools.long_memory import save_long_memory

        return save_long_memory(
            note, source="marker", source_id=marker_source_id(note), replay=replay
        )
    except Exception:
        return {"saved": False, "reason": "error", "memory_id": ""}


def _save_scoped_marker(note: str) -> dict[str, Any] | None:
    """Save a marked note into the turn principal's scoped personal memory.

    Non-local turns cannot write the legacy unscoped store (see
    :func:`_local_identity_turn`), but an authenticated principal in a
    private session has a scoped store of their own. The same screens
    as the checked save path apply (length, credentials) and duplicates
    are refused. The scoped store forgets by hard deletion, so — as in
    the scoped Web API itself — a marker written again as a new message
    after a forget saves again; there is no tombstone to match against.
    History rewrites never re-fire scoped saves (see save_memory_marker).
    Room (non-private)
    turns and the JSONL backend have no scoped personal store to write
    to, so they return None (no save), keeping the local-only fence
    for them.
    """
    try:
        from .identity_context import get_current_turn_context

        turn = get_current_turn_context()
        if turn is None or not turn.authenticated or not turn.private_session:
            return None
        from ..tools.long_memory import (
            NOTE_MAX_CHARS,
            _sqlite_path,
            _use_sqlite,
            looks_like_secret,
            note_key_for,
        )

        if not _use_sqlite():
            return None
        text = str(note or "").strip()
        if not text or len(text) > NOTE_MAX_CHARS or looks_like_secret(text):
            return {"saved": False, "reason": "screened", "memory_id": ""}
        from .memory_access import MemoryAccessContext, ScopedMemoryStore
        from .memory_store import open_memory_store

        store = open_memory_store(_sqlite_path())
        try:
            context = MemoryAccessContext.from_turn(turn, private_session=True)
            scoped = ScopedMemoryStore(store, context)
            key = note_key_for(text)
            for record in scoped.records():
                if str(record.get("owner_id") or "") != turn.principal_id:
                    # Notes shared through read grants are readable but
                    # are not the principal's own records: they must not
                    # block (or stand in for) the principal's own save.
                    continue
                if note_key_for(str(record.get("note") or "")) == key:
                    # A repeated explicit marker still marks the existing
                    # record as user-pinned, matching the local store's
                    # duplicate handling in save_long_memory.
                    try:
                        scoped.set_pinned(
                            str(record.get("memory_id") or ""),
                            True,
                            expected_revision=int(record.get("revision") or 0),
                        )
                    except Exception:
                        pass
                    return {
                        "saved": False,
                        "reason": "duplicate",
                        "memory_id": str(record.get("memory_id") or ""),
                    }
            record = scoped.append(text, pinned=True)
            return {
                "saved": True,
                "reason": "saved",
                "memory_id": str(record.get("memory_id") or ""),
            }
        finally:
            store.close()
    except Exception:
        return None
