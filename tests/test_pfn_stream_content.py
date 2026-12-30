from __future__ import annotations


from uagent.providers.llm_pfn import iter_pfn_stream_content, parse_pfn_stream_content


def test_pfn_stream_content_parser_has_no_host_dependency() -> None:
    stream = [
        {"choices": [{"delta": {"content": "a"}}]},
        {"choices": [{"delta": {"content": "b"}}]},
        {"choices": []},
    ]

    assert list(iter_pfn_stream_content(stream)) == ["a", "b"]
    assert parse_pfn_stream_content(iter(stream)) == "ab"
