from maeyr.runtime.a2a import (
    A2A_PAYLOAD_KEY,
    _strip_envelope,
    attach_envelope,
    context,
)


def test_strip_envelope_and_context():
    inputs = {"source": "JFK", A2A_PAYLOAD_KEY: {"run_id": "r1", "parent_step_id": "p1"}}
    cleaned = _strip_envelope(inputs)
    assert A2A_PAYLOAD_KEY not in cleaned
    assert cleaned["source"] == "JFK"
    assert context() == {"run_id": "r1", "parent_step_id": "p1"}


def test_attach_envelope():
    out = attach_envelope({"a": 1}, {"run_id": "x"})
    assert out[A2A_PAYLOAD_KEY] == {"run_id": "x"}
    assert out["a"] == 1


def test_next_invocation_without_an_envelope_drops_previous_context():
    _strip_envelope({A2A_PAYLOAD_KEY: {"run_id": "old"}})
    _strip_envelope({})
    assert context() == {}


def test_overlapping_invocations_are_isolated():
    import asyncio

    async def run():
        async def invoke(run_id):
            _strip_envelope({A2A_PAYLOAD_KEY: {"run_id": run_id}})
            await asyncio.sleep(0)
            return context()["run_id"]
        return await asyncio.gather(invoke("one"), invoke("two"))

    assert asyncio.run(run()) == ["one", "two"]


def test_malformed_legacy_payload_cannot_reuse_previous_envelope():
    _strip_envelope({A2A_PAYLOAD_KEY: {"run_id": "previous"}})
    assert _strip_envelope(None) is None
    assert context() == {}
