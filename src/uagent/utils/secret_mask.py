"""Secret masking helpers for logs and tool traces.

Keep this module free of higher-layer imports (tools/LLM) so both
``uagent.core`` and ``uagent.tools`` can reuse it safely.
"""

from __future__ import annotations

import json
import re
from typing import Any

SECRET_MASK = "********"

# Key names that look like secrets.
# Prefer compound forms (password/token/secret/...) over bare substrings
# so keys like session_action / session_id are not over-masked.
_SECRET_KEY_PATTERNS = [
    re.compile(pat, re.IGNORECASE)
    for pat in (
        r"pass(word|wd|code)?$",
        r"(^|[_-])pass(word|wd|code)?([_-]|$)",
        r"(^|[_-])pwd([_-]|$)",
        r"(^|[_-])token([_-]|$)",
        r"(^|[_-])secret([_-]|$)",
        r"api[_-]?key",
        r"access[_-]?key",
        r"private[_-]?key",
        r"(^|[_-])bearer([_-]|$)",
        r"(^|[_-])authorization([_-]|$)",
        r"auth[_-]?token",
        r"credential",
        r"(^|[_-])cookie([_-]|$)",
        r"session[_-]?(key|token|secret|cookie)",
        r"(^|[_-])sas([_-]|$)",
        r"(^|[_-])signature([_-]|$)",
        r"user[_-]?reply",  # raw answer for human_ask
    )
]

# Boolean / flag keys that contain "password" but are not secret values.
_SECRET_KEY_ALLOWLIST = frozenset(
    {
        "is_password",
        "use_password",
        "enable_password",
        "mask",
        "session_id",
        "session_action",
    }
)

# Selector / field identifiers that indicate a password-like input.
_PASSWORD_FIELD_PATTERNS = [
    re.compile(pat, re.IGNORECASE)
    for pat in (
        r"password",
        r"passwd",
        r"passcode",
        r"pwd",
        r"secret",
        r"credential",
        r"loginpassword",
        r"current[_-]?password",
        r"new[_-]?password",
        r"confirm[_-]?password",
        r"type\s*=\s*['\"]?password['\"]?",
        r"input\[type\s*=\s*['\"]?password['\"]?\]",
    )
]

# Browser action types whose "value" may hold typed secrets.
_BROWSER_SECRET_ACTION_TYPES = frozenset(
    {
        "fill",
        "keyboard_type",
        "type",
        "press_sequentially",
    }
)


def looks_like_secret_key(key: str) -> bool:
    """Return True if *key* looks like a secret-bearing field name."""
    if not key:
        return False
    # Normalize camelCase / PascalCase to snake_case for matching.
    ks = (
        re.sub(
            r"([a-z0-9])([A-Z])",
            lambda m: m.group(1) + "_" + m.group(2),
            str(key),
        )
        .replace("-", "_")
        .lower()
    )
    if ks in _SECRET_KEY_ALLOWLIST:
        return False
    return any(p.search(ks) for p in _SECRET_KEY_PATTERNS)


def looks_like_password_field(text: str | None) -> bool:
    """Return True if a selector / label / name looks password-related."""
    if not text:
        return False
    s = str(text)
    return any(p.search(s) for p in _PASSWORD_FIELD_PATTERNS)


def mask_value(v: Any) -> Any:
    """Replace a secret value with a fixed mask token."""
    if v is None:
        return None
    return SECRET_MASK


# Japanese secret labels (password / passcode / PIN), written as
# escapes so this module keeps non-ASCII out of its literals. They take
# the same "label: value" shape as the English labels; the separator
# also accepts the fullwidth colon these labels are commonly written
# with.
_JA_SECRET_LABELS = (
    r"\u30d1\u30b9\u30ef\u30fc\u30c9"
    r"|\u30d1\u30b9\u30b3\u30fc\u30c9"
    r"|\u6697\u8a3c\u756a\u53f7"
)
# Compound labels accept an underscore, a hyphen or a space between
# their parts ("api_key", "api-key" and "api key" alike): the space
# form is how these labels are commonly written in prose notes, and
# the memory screen that shared this rule used to cover it.
#
# The labels split into two groups. Distinctive labels (password and
# its variants, secret, and the Japanese labels) match even when a
# word character sits directly in front of them ("dbpassword:",
# "WiFi" + the Japanese password label): the word boundary after the
# label keeps ordinary words that merely contain one ("secretary:",
# "passwordless:") from matching. The remaining labels are common
# words on their own (token, bearer, cookie, ...), so they still
# require a non-alphanumeric character (or the start) in front.
# The separator also accepts the fullwidth colon and equals sign
# these labels are commonly written with in Japanese text.
_INLINE_SECRET_QUOTED_RE = re.compile(
    r"(?i)((?:(?:password|passwd|passcode|pwd|secret|" + _JA_SECRET_LABELS + r")\b"
    r"|(?<![A-Za-z0-9])(?:token|api[_\s-]?key|"
    r"access[_\s-]?key|access[_\s-]?token|refresh[_\s-]?token|"
    r"auth[_\s-]?token|client[_\s-]?secret|"
    r"private[_\s-]?key|bearer|credential|cookie|signature|nsec)\b)"
    r"[\"']?\s*[:=\uff1a\uff1d]\s*)([\"'])((?:\\.|(?!\2)[^\r\n])*)\2"
)
_INLINE_SECRET_RE = re.compile(
    r"(?i)((?:(?:password|passwd|passcode|pwd|secret|" + _JA_SECRET_LABELS + r")\b"
    r"|(?<![A-Za-z0-9])(?:token|api[_\s-]?key|"
    r"access[_\s-]?key|access[_\s-]?token|refresh[_\s-]?token|"
    r"auth[_\s-]?token|client[_\s-]?secret|"
    r"private[_\s-]?key|bearer|credential|"
    r"cookie|signature|nsec)\b)"
    r"[\"']?\s*[:=\uff1a\uff1d]\s*)([\"']?)([^\"'&\s,};]+)",
)
# Long alphabetic words are common in prose and should not be mistaken for
# opaque credentials. Require at least one digit or token punctuation.
_TOKEN_LIKE_LOOKAHEAD = r"(?=[A-Za-z0-9._~+/-]*[0-9._~+/-])"
_TOKEN_LIKE_CHARS = r"[A-Za-z0-9._~+/-]"
_BEARER_RE = re.compile(
    r"(?i)(\bbearer\s+)"
    r"(?:(?=[A-Za-z0-9._~+/-]*[0-9._~+/])[A-Za-z0-9._~+/-]+|[A-Za-z]{16,}=*)"
    r"(?=[ \t]*(?:[,;]|[\"']|\r?$))"
)
_URL_PASSWORD_RE = re.compile(
    r"(://[^/@\s:]+:)([^/@\s]+)(@)",
)


_COOKIE_HEADER_RE = re.compile(r"(?i)(\bCookie\s*:\s*)(.*)")
_AUTHORIZATION_HEADER_RE = re.compile(
    r"(?im)(\bAuthorization[ 	]*:[ 	]*(?:Bearer|Basic)[ 	]+)"
    r"([A-Za-z0-9._~+/-]+=*)"
    r"(?=[ 	]*(?:[,;]|\r?$|Authorization[ 	]*:))"
)
_AUTHORIZATION_PARAMETER_RE = re.compile(
    r"(?im)(\bAuthorization[ \t]*:[ \t]*)"
    r"(?!Basic\b|Bearer\b)([A-Za-z][A-Za-z0-9._+-]*)[ \t]+"
    r"(?=[A-Za-z][A-Za-z0-9_-]*[ \t]*=)([^\r\n]+)"
)
_AUTHORIZATION_SCHEME_TOKEN_RE = re.compile(
    r"(?im)(\bAuthorization[ \t]*:[ \t]*)"
    r"(?!Basic\b|Bearer\b|Digest\b)([A-Za-z][A-Za-z0-9._+-]*)[ \t]+"
    r"([A-Za-z0-9._~+/-]+=*)"
    r"(?=[ \t]*(?:[,;]|\r?$|Authorization[ \t]*:))"
)
_AUTHORIZATION_OPAQUE_HEADER_RE = re.compile(
    r"(?im)(^[ 	]*Authorization[ 	]*:[ 	]*)"
    + _TOKEN_LIKE_LOOKAHEAD
    + r"("
    + _TOKEN_LIKE_CHARS
    + r"{24,}=*)"
)
_BARE_API_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]+\b")


def _mask_custom_authorization_token(match: re.Match[str]) -> str:
    """Mask opaque values for explicitly shaped custom authorization schemes."""
    scheme = match.group(2)
    credential = match.group(3)
    normalized_scheme = re.sub(r"[^a-z0-9]", "", scheme.lower())
    known_scheme = normalized_scheme in {
        "apikey",
        "oauth",
        "oauth1",
        "oauth2",
        "signature",
        "token",
        "hmac",
        "mac",
    }
    scheme_looks_custom = any(char.isupper() for char in scheme[1:]) or any(
        char in "._+-" or char.isdigit() for char in scheme
    )
    credential_looks_opaque = any(
        char.isdigit() or char in "._~+/" for char in credential
    )
    if not (known_scheme or scheme_looks_custom or credential_looks_opaque):
        return match.group(0)
    return f"{match.group(1)}{scheme} {SECRET_MASK}"


def _mask_inline_secrets(text: str) -> str:
    """Mask secret-looking values embedded in otherwise generic strings."""
    text = _COOKIE_HEADER_RE.sub(r"\1" + SECRET_MASK, text)
    text = _AUTHORIZATION_HEADER_RE.sub(r"\1" + SECRET_MASK, text)
    text = _AUTHORIZATION_PARAMETER_RE.sub(r"\1\2 " + SECRET_MASK, text)
    text = _AUTHORIZATION_SCHEME_TOKEN_RE.sub(_mask_custom_authorization_token, text)
    text = _AUTHORIZATION_OPAQUE_HEADER_RE.sub(r"\1" + SECRET_MASK, text)
    text = _BEARER_RE.sub(r"\1" + SECRET_MASK, text)
    text = _INLINE_SECRET_QUOTED_RE.sub(
        lambda match: f"{match.group(1)}{match.group(2)}{SECRET_MASK}{match.group(2)}",
        text,
    )
    text = _INLINE_SECRET_RE.sub(r"\1\2" + SECRET_MASK, text)
    text = _URL_PASSWORD_RE.sub(r"\1" + SECRET_MASK + r"\3", text)
    text = _BARE_API_TOKEN_RE.sub(SECRET_MASK, text)
    return text


# Bare credential shapes (provider-issued tokens and private-key
# headers). The inline masker does not cover these: they carry no
# label for it to anchor on.
SECRET_SHAPE_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AKIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)


# Detection-only counterpart of the inline patterns above, for
# :func:`contains_secret`. The masker deliberately stops its value
# at delimiter characters (``&``, ``,``, ``;``, ``}`` -- they end a
# value inside URLs, JSON and header lists), so a labelled value
# that *starts* with one of those characters is never masked and a
# masker-difference check cannot see it. Detection accepts any
# non-whitespace value after a label and a separator, which is also
# the coverage the memory screen had before it shared this rule.
#
# Detection is deliberately a superset of the masking patterns in
# one more way: the compound labels (api key, access key, access
# token, refresh token, auth token, client secret, private key)
# match even when an alphanumeric prefix sits directly in front of
# them ("openaiApiKey:", "githubAuthToken ="), as the removed
# memory-specific screen did. Refusing a save is cheaper than
# leaking a credential, so detection may be broader than masking;
# the masking patterns above keep their prefix restriction, and
# single common-word labels (token, bearer, ...) keep it here too,
# so ordinary prefixed words do not start refusing saves.
_LABELLED_SECRET_VALUE_RE = re.compile(
    r"(?i)(?:(?:password|passwd|passcode|pwd|secret|"
    r"api[_\s-]?key|access[_\s-]?key|access[_\s-]?token|"
    r"refresh[_\s-]?token|auth[_\s-]?token|client[_\s-]?secret|"
    r"private[_\s-]?key|" + _JA_SECRET_LABELS + r")\b"
    r"|(?<![A-Za-z0-9])(?:token|bearer|credential|"
    r"cookie|signature|nsec)\b)"
    r"[\"']?\s*[:=\uff1a\uff1d]\s*\S+"
)


def _secret_value_has_content(value: Any) -> bool:
    """Return True when a structured value carries anything to mask."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value)
    if isinstance(value, dict):
        return any(_secret_value_has_content(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_secret_value_has_content(item) for item in value)
    return True


def _structured_secret_in_value(value: Any) -> bool:
    """Return True when a parsed JSON value hides a credential.

    This mirrors the structured screening the session redactor
    applies to parsed JSON: a key that :func:`looks_like_secret_key`
    accepts, holding a value with content, is a credential whatever
    the key's exact spelling (``authorization``, ``session_key`` and
    the other key forms the inline label patterns do not anchor on).
    String values are screened with the full detector as well: JSON
    decoding restores escapes such as ``\\u003a``, so a decoded value
    can carry an inline credential (``password: …``) that the still
    escaped text in the original note does not reveal. Each nested
    JSON layer decodes to a shorter string, so this recursion ends.
    """
    if isinstance(value, dict):
        for key, item in value.items():
            # The session redactor strips a key before classifying it,
            # so a whitespace-padded secret key is masked there; strip
            # here too, on the detection side only.
            if looks_like_secret_key(str(key).strip()) and _secret_value_has_content(
                item
            ):
                return True
            if _structured_secret_in_value(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_structured_secret_in_value(item) for item in value)
    if isinstance(value, str):
        return contains_secret(value)
    return False


def _contains_structured_secret(text: str) -> bool:
    """Return True when JSON embedded in *text* hides a credential.

    The inline patterns cannot see keys such as ``authorization`` or
    ``session_key`` inside a JSON object, while the session redactor
    parses JSON and masks those keys' values. Scanning every object
    or array start with a real JSON parser (rather than a pattern)
    keeps detection aligned with that redaction, and also covers
    JSON embedded in a prose note, which detection may do because
    refusing a save is cheaper than leaking a credential.
    """
    if "{" not in text and "[" not in text:
        return False
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            parsed, _end = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        if _structured_secret_in_value(parsed):
            return True
    return False


def contains_secret(text: str) -> bool:
    """Return True when *text* carries a credential value.

    This is the detection counterpart of the masking in this module:
    it answers "would the persisted-record redaction hide something
    in this text?" so a caller that must refuse secrets outright
    (a long-term memory save) shares one rule with the session store
    instead of keeping a second, narrower list. Detection is a
    superset of masking -- it also catches values the masker cannot
    mask (ones starting with a delimiter character) and compound
    labels with an alphanumeric prefix -- because refusing a save is
    cheaper than leaking a credential. Bare credential shapes are
    included because the inline masker does not cover them. A
    mention without a value (a rotation schedule, a policy note) is
    not a secret.
    """
    value = str(text or "")
    if not value:
        return False
    if SECRET_SHAPE_RE.search(value):
        return True
    if _LABELLED_SECRET_VALUE_RE.search(value):
        return True
    if _contains_structured_secret(value):
        return True
    return _mask_inline_secrets(value) != value


def _mask_browser_action(
    action: dict[str, Any], *, truncate: bool = True
) -> dict[str, Any]:
    """Mask secret-bearing fields inside a single browser action dict."""
    out = dict(action)
    a_type = str(out.get("type") or "").lower()

    # fill / keyboard_type: mask value when selector or name looks password-like
    if a_type in _BROWSER_SECRET_ACTION_TYPES:
        selector = out.get("selector")
        name = out.get("name")
        label = out.get("label")
        if (
            looks_like_password_field(selector)
            or looks_like_password_field(name)
            or looks_like_password_field(label)
            or looks_like_secret_key(str(selector or ""))
        ):
            if "value" in out:
                out["value"] = mask_value(out.get("value"))

    # http auth style fields if present on any action
    for k in list(out.keys()):
        if looks_like_secret_key(str(k)):
            out[k] = mask_value(out[k])

    # Every remaining field still needs the general recursive masking:
    # an evaluate action's expression, or a nested payload, can carry
    # inline secrets the targeted handling above does not look at.
    # The wholesale masks applied above are idempotent under it.
    return {k: mask_args(v, truncate=truncate) for k, v in out.items()}


def mask_args(args: Any, *, truncate: bool = True) -> Any:
    """Recursively walk arguments and mask secret values.

    Also understands browser_playwright-style ``actions`` lists:
    if an action is ``fill``/``keyboard_type`` and its selector looks
    password-related, the ``value`` is masked even though the key is
    just ``value``.

    ``truncate=False`` keeps long strings whole (still secret-masked);
    the default truncation is a display-size guard for bounded views,
    and callers that render values in full opt out of it.
    """
    if isinstance(args, dict):
        out: dict[str, Any] = {}
        for k, v in args.items():
            ks = str(k)
            if looks_like_secret_key(ks):
                out[k] = mask_value(v)
            elif ks == "actions" and isinstance(v, list):
                masked_actions: list[Any] = []
                for item in v:
                    if isinstance(item, dict):
                        masked_actions.append(
                            _mask_browser_action(item, truncate=truncate)
                        )
                    else:
                        masked_actions.append(mask_args(item, truncate=truncate))
                out[k] = masked_actions
            else:
                out[k] = mask_args(v, truncate=truncate)
        return out
    if isinstance(args, list):
        return [mask_args(item, truncate=truncate) for item in args]
    if isinstance(args, str):
        args = _mask_inline_secrets(args)
        if truncate and len(args) > 300:
            return args[:20] + "...(truncated)..." + args[-20:]
    return args


def mask_tool_call_arguments_json(arguments: str | None) -> str:
    """Mask secrets inside a tool-call ``arguments`` JSON string.

    Returns the original string if it is not valid JSON.
    """
    if not arguments or not isinstance(arguments, str):
        return arguments or ""
    try:
        parsed = json.loads(arguments)
    except Exception:
        # Best-effort fallback for non-JSON / partial payloads:
        # mask fill value when selector looks password-like.
        return _mask_password_fill_in_text(arguments)
    if not isinstance(parsed, (dict, list)):
        return arguments
    masked = mask_args(parsed)
    try:
        return json.dumps(masked, ensure_ascii=False)
    except Exception:
        return arguments


_FILL_PASSWORD_VALUE_RE = re.compile(
    r'("type"\s*:\s*"(?:fill|keyboard_type|type)"\s*,(?:(?!"type"\s*:).)*?'
    r'"(?:selector|name|label)"\s*:\s*"[^"]*(?:password|passwd|pwd|secret|credential)[^"]*"'
    r'(?:(?!"type"\s*:).)*?"value"\s*:\s*")([^"]*)(")',
    re.IGNORECASE | re.DOTALL,
)


def _mask_password_fill_in_text(text: str) -> str:
    """Best-effort regex mask for password fill values in raw text/JSON."""
    if not text:
        return text
    return _FILL_PASSWORD_VALUE_RE.sub(r"\1" + SECRET_MASK + r"\3", text)


def mask_message(obj: Any) -> Any:
    """Recursively mask sensitive information for logging.

    Handles:
    - human_ask password replies (``display_reply == [SECRET]``)
    - secret-looking keys (password/token/...)
    - browser_playwright fill values for password-like selectors
    - tool_calls[].function.arguments JSON strings
    """
    if isinstance(obj, dict):
        new_dict: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)

            # Fast human_ask detection: sub-string check before costly json.loads
            if (
                ks == "content"
                and isinstance(v, str)
                and v[:1] == "{"
                and v[-1:] == "}"
                and "human_ask" in v
            ):
                try:
                    parsed = json.loads(v)
                    if isinstance(parsed, dict) and parsed.get("tool") == "human_ask":
                        if parsed.get("display_reply") == "[SECRET]":
                            parsed["user_reply"] = SECRET_MASK
                        v = json.dumps(parsed, ensure_ascii=False)
                    elif isinstance(parsed, dict) and isinstance(parsed.get("d"), dict):
                        # Standard envelope: the human_ask payload is in d.
                        inner = parsed["d"]
                        if (
                            inner.get("tool") == "human_ask"
                            and inner.get("display_reply") == "[SECRET]"
                        ):
                            inner["user_reply"] = SECRET_MASK
                            v = json.dumps(parsed, ensure_ascii=False)
                except Exception:
                    pass
                new_dict[k] = mask_message(v)
                continue

            # tool call arguments are often a JSON string
            if ks == "arguments" and isinstance(v, str):
                new_dict[k] = mask_tool_call_arguments_json(v)
                continue

            if looks_like_secret_key(ks):
                new_dict[k] = mask_value(v)
                continue

            if ks == "actions" and isinstance(v, list):
                new_dict[k] = mask_args({ks: v})[ks]
                continue

            new_dict[k] = mask_message(v)
        return new_dict
    if isinstance(obj, list):
        return [mask_message(x) for x in obj]
    return obj
