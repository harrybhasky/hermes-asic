"""Native protocol library (examples/*.kasm) on the golden model, against independent reference peers and
decoders (tests/proto/peers.py). The same cases are replayed on the RTL by test/lockstep (`protocols` test)."""
import pytest

from proto.bench import replay_world
from proto.cases import CASES


@pytest.mark.parametrize("name", sorted(CASES))
def test_protocol_case(name):
    case = CASES[name]
    bench = case.build()
    res = bench.result()
    case.check(res)
    if case.make_world:                  # the world is a pure function of the output trace
        replay_world(case.make_world(), res.outs, res.pads, res.start)
