from types import SimpleNamespace

from uagent.providers import llm_pfn


def test_parse_pfn_response_normalizes_tool_call():
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    tool_calls=[
                        SimpleNamespace(
                            id="call-1",
                            function=SimpleNamespace(
                                name="demo", arguments={"value": 1}
                            ),
                        )
                    ],
                )
            )
        ]
    )
    text, calls = llm_pfn.parse_pfn_response(response)
    assert text == ""
    assert calls[0]["id"] == "call-1"
    assert calls[0]["function"]["name"] == "demo"
    assert calls[0]["function"]["arguments"] == '{"value": 1}'


def test_parse_pfn_response_recovers_json_content_tool_call():
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content='{"name":"tool_catalog","arguments":{"query":"weather"}}',
                    tool_calls=[],
                )
            )
        ]
    )
    text, calls = llm_pfn.parse_pfn_response(response)
    assert text == ""
    assert calls[0]["function"]["name"] == "tool_catalog"
