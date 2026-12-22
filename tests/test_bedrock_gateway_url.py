"""Bedrock gateway route: base URL normalization for official endpoints.

The gateway route (UAGENT_BEDROCK_API=gateway) hands
UAGENT_BEDROCK_BASE_URL to the OpenAI client. A bedrock-runtime
endpoint carried over from a Converse setup is the bare host, but the
OpenAI-compatible surface on AWS's official Bedrock hosts lives under
``/openai/v1``; without the suffix the client posts to ``/responses``
on the bare host and nothing usable comes back.
``normalize_gateway_base_url`` completes the suffix for official
hosts only and leaves every other URL (proxies, third-party gateways)
untouched.
"""

from __future__ import annotations

import pytest

from uagent.providers.bedrock_api_mode import normalize_gateway_base_url


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        # Bare official hosts gain the /openai/v1 suffix.
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com/",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-runtime-fips.eu-west-1.amazonaws.com",
            "https://bedrock-runtime-fips.eu-west-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-mantle.us-east-1.api.aws",
            "https://bedrock-mantle.us-east-1.api.aws/openai/v1",
        ),
        # Already in gateway form: unchanged.
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-mantle.us-east-1.api.aws/openai/v1/",
            "https://bedrock-mantle.us-east-1.api.aws/openai/v1",
        ),
        # Mantle's /v1 base is valid for most models (only some use
        # /openai/v1): an explicitly configured /v1 base is preserved,
        # not rewritten to /v1/openai/v1.
        (
            "https://bedrock-mantle.us-east-1.api.aws/v1",
            "https://bedrock-mantle.us-east-1.api.aws/v1",
        ),
        (
            "https://bedrock-mantle.us-east-1.api.aws/v1/",
            "https://bedrock-mantle.us-east-1.api.aws/v1",
        ),
        # A full request URL copied from the docs reduces to the base form.
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1/responses",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-mantle.us-east-1.api.aws/openai/v1/chat/completions",
            "https://bedrock-mantle.us-east-1.api.aws/openai/v1",
        ),
        (
            "https://bedrock-mantle.us-east-1.api.aws/v1/responses",
            "https://bedrock-mantle.us-east-1.api.aws/v1",
        ),
        (
            "https://bedrock-mantle.us-east-1.api.aws/v1/chat/completions",
            "https://bedrock-mantle.us-east-1.api.aws/v1",
        ),
        # A query or fragment copied along with the URL is dropped
        # before the suffix checks; otherwise it would sit in the
        # middle of the completed base URL.
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1/responses?x=1",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com?x=1",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1?x=1",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        (
            "https://bedrock-mantle.us-east-1.api.aws/v1?x=1",
            "https://bedrock-mantle.us-east-1.api.aws/v1",
        ),
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1/responses?x=1#frag",
            "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
        ),
        # Non-official hosts are never rewritten, not even their
        # query string: a proxy may carry authentication or routing
        # parameters there.
        (
            "https://proxy.example.com",
            "https://proxy.example.com",
        ),
        (
            "https://proxy.example.com/v1?token=abc#frag",
            "https://proxy.example.com/v1?token=abc#frag",
        ),
        (
            "https://proxy.example.com/openai/v1",
            "https://proxy.example.com/openai/v1",
        ),
        # A lookalike host that merely starts with the official name is
        # not an AWS host.
        (
            "https://bedrock-runtime.us-east-1.amazonaws.com.evil.example",
            "https://bedrock-runtime.us-east-1.amazonaws.com.evil.example",
        ),
        # Empty input stays empty.
        ("", ""),
        (None, ""),
    ],
)
def test_normalize_gateway_base_url(given, expected):
    assert normalize_gateway_base_url(given) == expected
