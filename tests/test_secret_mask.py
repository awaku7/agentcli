from __future__ import annotations

import json

from uagent.utils.secret_mask import (
    SECRET_MASK,
    _mask_inline_secrets,
    contains_secret,
    looks_like_password_field,
    looks_like_secret_key,
    mask_args,
    mask_message,
    mask_tool_call_arguments_json,
)


def test_looks_like_secret_key_basic():
    assert looks_like_secret_key("password")
    assert looks_like_secret_key("api_key")
    assert looks_like_secret_key("accessToken")
    assert not looks_like_secret_key("is_password")
    assert not looks_like_secret_key("username")


def test_looks_like_password_field_selector():
    assert looks_like_password_field('[data-testid="loginPasswordInput"]')
    assert looks_like_password_field("input[type=password]")
    assert looks_like_password_field("#password")
    assert not looks_like_password_field('[data-testid="loginUsernameInput"]')


def test_mask_args_password_key():
    masked = mask_args({"password": "secret123", "user": "alice"})
    assert masked["password"] == SECRET_MASK
    assert masked["user"] == "alice"


def test_mask_args_browser_fill_password_selector():
    args = {
        "session_id": "bp_test",
        "session_action": "act",
        "actions": [
            {
                "type": "fill",
                "selector": '[data-testid="loginUsernameInput"]',
                "value": "ukawa.bsky.social",
            },
            {
                "type": "fill",
                "selector": '[data-testid="loginPasswordInput"]',
                "value": "super-secret-password",
            },
            {
                "type": "keyboard_type",
                "selector": "input[type=password]",
                "value": "another-secret",
            },
            {"type": "click", "selector": "button"},
        ],
    }
    masked = mask_args(args)
    assert masked["actions"][0]["value"] == "ukawa.bsky.social"
    assert masked["actions"][1]["value"] == SECRET_MASK
    assert masked["actions"][2]["value"] == SECRET_MASK
    assert masked["actions"][3]["type"] == "click"
    # session_id / session_action should remain (not over-masked)
    assert masked["session_id"] == "bp_test"
    assert masked["session_action"] == "act"


def test_mask_tool_call_arguments_json():
    raw = json.dumps(
        {
            "actions": [
                {
                    "type": "fill",
                    "selector": '[data-testid="loginPasswordInput"]',
                    "value": "plain-password",
                }
            ]
        },
        ensure_ascii=False,
    )
    masked = mask_tool_call_arguments_json(raw)
    parsed = json.loads(masked)
    assert parsed["actions"][0]["value"] == SECRET_MASK
    assert "plain-password" not in masked


def test_mask_message_tool_calls():
    msg = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "browser_playwright",
                    "arguments": json.dumps(
                        {
                            "actions": [
                                {
                                    "type": "fill",
                                    "selector": '[data-testid="loginPasswordInput"]',
                                    "value": "kq767efebsky",
                                }
                            ]
                        }
                    ),
                },
            }
        ],
    }
    masked = mask_message(msg)
    args = masked["tool_calls"][0]["function"]["arguments"]
    assert "kq767efebsky" not in args
    assert SECRET_MASK in args


def test_mask_message_human_ask_secret():
    content = json.dumps(
        {
            "tool": "human_ask",
            "display_reply": "[SECRET]",
            "user_reply": "my-password",
        }
    )
    masked = mask_message({"role": "tool", "content": content})
    parsed = json.loads(masked["content"])
    assert parsed["user_reply"] == SECRET_MASK


def test_inline_secret_mask_covers_bearer_cookie_and_camel_case_keys():
    raw = (
        "Authorization: Bearer bearer-dummy; "
        "accessToken=camel-dummy; Cookie: session=dummy-cookie\n"
        "Authorization: Basic basic-dummy"
    )

    masked = _mask_inline_secrets(raw)

    assert "bearer-dummy" not in masked
    assert "camel-dummy" not in masked
    assert "dummy-cookie" not in masked
    assert "basic-dummy" not in masked
    assert SECRET_MASK in masked


def test_authorization_prose_keeps_remainder_but_header_credentials_are_masked():
    prose = "Authorization: required; visit https://example/approve"
    spaced_prose = "Authorization: required ; visit https://example/approve?next=home"
    bearer_prose = '"Bearer authentication is common"'
    long_bearer_prose = "Bearer responsibilities are assigned here"
    basic_prose = "Authorization: Basic authentication is described here"
    raw_header_prose = "Authorization: responsibilities are assigned here"
    header = "Authorization: Bearer bearer-header-dummy; keep this note"
    basic_header = "Authorization: Basic basic-dummy"
    alpha_basic_header = "Authorization: Basic YTphYWFh"
    alpha_bearer_header = "Authorization: Bearer alphabeticbearertoken"
    crlf_header = "Authorization: Basic YTphYWFh\r\nHost: example"
    opaque_header = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature"
    )

    assert _mask_inline_secrets(prose) == prose
    assert _mask_inline_secrets(spaced_prose) == spaced_prose
    assert _mask_inline_secrets(bearer_prose) == bearer_prose
    assert _mask_inline_secrets(long_bearer_prose) == long_bearer_prose
    assert _mask_inline_secrets(basic_prose) == basic_prose
    assert _mask_inline_secrets(raw_header_prose) == raw_header_prose
    assert _mask_inline_secrets(header) == (
        "Authorization: Bearer ********; keep this note"
    )
    assert _mask_inline_secrets(basic_header) == "Authorization: Basic ********"
    assert _mask_inline_secrets(alpha_basic_header) == "Authorization: Basic ********"
    assert _mask_inline_secrets(alpha_bearer_header) == (
        "Authorization: Bearer ********"
    )
    assert _mask_inline_secrets(crlf_header) == (
        "Authorization: Basic ********\r\nHost: example"
    )
    assert "eyJhbGciOiJIUzI1NiJ9" not in _mask_inline_secrets(opaque_header)
    assert SECRET_MASK in _mask_inline_secrets(opaque_header)


def test_authorization_unknown_schemes_and_short_bearers_are_masked_without_prose_loss():
    assert _mask_inline_secrets("Authorization: ApiKey abc123") == (
        "Authorization: ApiKey ********"
    )
    assert _mask_inline_secrets("Authorization: ApiKey abcdef") == (
        "Authorization: ApiKey ********"
    )
    assert _mask_inline_secrets("Authorization: permission needed") == (
        "Authorization: permission needed"
    )
    assert (
        _mask_inline_secrets('Authorization: Digest username="Mufasa", realm="test"')
        == "Authorization: Digest ********"
    )
    assert _mask_inline_secrets("Bearer abc123") == "Bearer ********"
    assert _mask_inline_secrets("Bearer abcdefghijklmnopqrstuvwxyz") == (
        "Bearer ********"
    )
    quoted_prose = '"Bearer authentication is common"'
    assert _mask_inline_secrets(quoted_prose) == quoted_prose


def test_quoted_inline_secret_is_masked_as_a_whole_value():
    assert _mask_inline_secrets("password: 'correct horse battery staple'") == (
        "password: '********'"
    )


def test_namespaced_environment_secret_assignments_are_masked():
    raw = (
        "OPENAI_API_KEY=openai-key-dummy "
        "AWS_SECRET_ACCESS_KEY=aws-secret-dummy "
        "UAGENT_AUTH_TOKEN=uagent-token-dummy"
    )

    masked = _mask_inline_secrets(raw)

    assert "OPENAI_API_KEY=********" in masked
    assert "AWS_SECRET_ACCESS_KEY=********" in masked
    assert "UAGENT_AUTH_TOKEN=********" in masked
    assert "openai-key-dummy" not in masked
    assert "aws-secret-dummy" not in masked
    assert "uagent-token-dummy" not in masked


def test_mask_inline_secrets_japanese_labels():
    assert (
        _mask_inline_secrets("パスワード: hunter2secret")
        == "パスワード: " + SECRET_MASK
    )
    assert (
        _mask_inline_secrets("パスワード：hunter2secret")
        == "パスワード：" + SECRET_MASK
    )
    assert _mask_inline_secrets("暗証番号: 1234") == "暗証番号: " + SECRET_MASK
    assert _mask_inline_secrets("パスコード: 9876") == "パスコード: " + SECRET_MASK
    # A mention without a value is left alone.
    assert (
        _mask_inline_secrets("パスワードの変更は毎月1日に行う")
        == "パスワードの変更は毎月1日に行う"
    )


def test_inline_secret_mask_covers_space_separated_compound_labels():
    assert _mask_inline_secrets("api key: dummycredential123") == (
        "api key: " + SECRET_MASK
    )
    assert _mask_inline_secrets("private key = dummycredential123") == (
        "private key = " + SECRET_MASK
    )
    assert _mask_inline_secrets("access key: dummycredential123") == (
        "access key: " + SECRET_MASK
    )
    assert _mask_inline_secrets("api key: 'dummy credential 123'") == (
        "api key: '" + SECRET_MASK + "'"
    )
    # A mention without a labelled value is left alone.
    assert (
        _mask_inline_secrets("the api key rotation is monthly")
        == "the api key rotation is monthly"
    )


def test_inline_secret_mask_covers_prefixed_and_auth_labels():
    # Distinctive labels match even with a word character directly in
    # front of them, as the memory screen covered before unification.
    assert _mask_inline_secrets("dbpassword: hunter2") == "dbpassword: " + SECRET_MASK
    assert _mask_inline_secrets("mypassword=hunter2") == "mypassword=" + SECRET_MASK
    assert _mask_inline_secrets("mysecret: hunter2") == "mysecret: " + SECRET_MASK
    assert _mask_inline_secrets("WiFiパスワード: hunter2secret") == (
        "WiFiパスワード: " + SECRET_MASK
    )
    # The auth-token compound, in its concatenated and camelCase forms.
    assert _mask_inline_secrets("authToken: dummycredential123") == (
        "authToken: " + SECRET_MASK
    )
    assert _mask_inline_secrets("authtoken = dummycredential123") == (
        "authtoken = " + SECRET_MASK
    )
    # The fullwidth equals sign is a separator too.
    assert _mask_inline_secrets("パスワード＝hunter2secret") == (
        "パスワード＝" + SECRET_MASK
    )
    # Ordinary words that merely contain a distinctive label do not
    # match: the boundary after the label still has to be there.
    assert _mask_inline_secrets("secretary: John Smith") == "secretary: John Smith"
    assert _mask_inline_secrets("passwordless: enabled") == "passwordless: enabled"


def test_contains_secret_covers_session_redaction_forms():
    # Labelled assignments, bearer tokens and connection-string
    # passwords: the forms redact_sensitive masks in session records.
    assert contains_secret("deploy token = abcdef123456")
    # Space-separated compound labels, as the memory screen covered
    # before it shared this rule.
    assert contains_secret("api key: dummycredential123")
    assert contains_secret("private key = dummycredential123")
    assert contains_secret("access key: dummycredential123")
    assert contains_secret("authToken: dummycredential123")
    assert contains_secret("dbpassword: hunter2")
    assert contains_secret("WiFiパスワード: hunter2secret")
    assert contains_secret("パスワード＝hunter2secret")
    # Prefixed compound labels: detection is broader than masking
    # here on purpose (refusing is cheaper than leaking), while
    # prefixed single common-word labels still pass.
    assert contains_secret("openaiApiKey: dummycredential123")
    assert contains_secret("githubAuthToken = dummycredential123")
    assert contains_secret("githubAccessToken= dummycredential123")
    assert contains_secret("sshPrivateKey: dummycredential123")
    assert contains_secret("myauthtoken: dummycredential123")
    assert contains_secret("someAccessKey: dummycredential123")
    assert contains_secret("xRefreshToken: dummycredential123")
    assert contains_secret("myClientSecret: dummycredential123")
    assert not contains_secret("mytoken: dummycredential123")
    assert not contains_secret("API keys rotate monthly")
    # Labelled values starting with a delimiter character: the masker
    # stops at those characters, so detection needs its own pattern.
    assert contains_secret("password: &hunter2")
    assert contains_secret("password: ,hunter2")
    assert contains_secret("token: ;abc123")
    assert contains_secret("パスワード: }hunter2")
    # A label with no value at all is still just a mention.
    assert not contains_secret("password:")
    assert not contains_secret("secretary: John Smith")
    assert not contains_secret("passwordless: enabled")
    assert contains_secret("Authorization: Bearer abcdef1234567890")
    assert contains_secret("postgres://bob:pa55word@db/x")
    assert contains_secret("パスワード: hunter2secret")
    # Bare credential shapes the inline masker cannot anchor on.
    assert contains_secret("sk-abcdefghijklmnopqrstuvwxyz0123456789")
    assert contains_secret("-----BEGIN RSA PRIVATE KEY-----")
    # Structured JSON: the session redactor parses JSON and masks
    # the values of secret-looking keys, including key forms the
    # inline label patterns do not anchor on.
    assert contains_secret('{"authorization": "Basic dXNlcjpwYXNz"}')
    assert contains_secret('{"session_key": "dummycredential123"}')
    assert contains_secret('{"nested": {"session_token": "dummycredential123"}}')
    assert contains_secret('[{"authorization": "Basic dXNlcjpwYXNz"}]')
    assert contains_secret('note: {"session_key": "dummycredential123"}')
    # JSON decoding restores escaped separators, so a decoded string
    # value can carry an inline credential under an ordinary key.
    assert contains_secret(r'{"normal": "password\u003a hunter2"}')
    assert contains_secret(r'{"normal": "password\u003d hunter2"}')
    assert contains_secret(r'[{"normal": "api_key\u003a dummycredential123"}]')
    assert contains_secret(r'{"outer": {"normal": "token\u003a dummycredential123"}}')
    assert not contains_secret(r'{"normal": "password\u003a"}')
    assert not contains_secret(r'{"normal": "colon\u003a inside a sentence"}')
    # The session redactor strips keys before classifying them, so
    # whitespace-padded secret keys are masked there too.
    assert contains_secret('{" authorization ": "Basic dXNlcjpwYXNz"}')
    assert contains_secret('{"authorization ": "Basic dXNlcjpwYXNz"}')
    assert contains_secret('{" session_key": "dummycredential123"}')
    assert not contains_secret('{" normal ": "hello"}')
    # A secret-looking key with no value, and ordinary JSON, pass.
    assert not contains_secret('{"authorization": null}')
    assert not contains_secret('{"session_key": ""}')
    assert not contains_secret('{"session_id": "abc123"}')
    assert not contains_secret('{"normal": "hello"}')
    # Mentions without a value are not secrets.
    assert not contains_secret("トークンの更新は毎月1日")
    assert not contains_secret("パスワードは保存しない方針")
    assert not contains_secret("テストは pytest を使う")
    assert not contains_secret("")
