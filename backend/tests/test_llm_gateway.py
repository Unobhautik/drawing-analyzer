import json

import pytest

from app.pipeline.llm import Gateway, Provider, ProviderError, RateLimited


class Fake(Provider):
    def __init__(self, name, replies):
        super().__init__(name, "fake-model", "key", rpm=100, daily=100)
        self.replies = list(replies)
        self.calls = 0

    def call(self, prompt, image_png):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_answer_is_cached(tmp_path):
    p = Fake("a", ['```json\n{"part_number": "BR-1042"}\n```'])
    gw = Gateway([p], cache_dir=str(tmp_path), mode="live")
    out, rec = gw.ask_json("prompt", b"png")
    assert out == {"part_number": "BR-1042"}
    assert rec["provider"] == "a" and not rec["cached"]

    # second call with the same crop never reaches the provider
    out2, rec2 = gw.ask_json("prompt", b"png")
    assert out2 == out and rec2["cached"] and p.calls == 1

    # replay mode reads the cache and nothing else
    replay = Gateway([], cache_dir=str(tmp_path), mode="replay")
    assert replay.ask_json("prompt", b"png")[0] == out
    assert replay.ask_json("other", b"png")[0] is None


def test_falls_back_to_next_provider(tmp_path):
    a = Fake("a", [ProviderError("a 500")])
    b = Fake("b", ['{"x": 1}'])
    out, rec = Gateway([a, b], cache_dir=str(tmp_path), mode="live").ask_json("p", b"i")
    assert out == {"x": 1} and rec["provider"] == "b"


def test_all_rate_limited_raises_with_retry_time(tmp_path):
    a = Fake("a", [RateLimited("a", 30)])
    b = Fake("b", [RateLimited("b", 12)])
    with pytest.raises(RateLimited) as e:
        Gateway([a, b], cache_dir=str(tmp_path), mode="live").ask_json("p", b"i")
    assert e.value.retry_after == 12


def test_circuit_opens_after_three_failures(tmp_path):
    a = Fake("a", [ProviderError("x")] * 3)
    gw = Gateway([a], cache_dir=str(tmp_path), mode="live")
    for i in range(3):
        out, rec = gw.ask_json(f"p{i}", b"i")
        assert out is None and rec["status"] == "error"
    gw.ask_json("p4", b"i")
    assert a.calls == 3


def test_off_mode_does_nothing(tmp_path):
    a = Fake("a", ['{"x": 1}'])
    gw = Gateway([a], cache_dir=str(tmp_path), mode="off")
    assert not gw.enabled
    # cache dir is empty, so nothing comes back
    assert gw.ask_json("p", b"i")[0] is None and a.calls == 0
    assert json.dumps(gw.ask_json("p", b"i")[1])
