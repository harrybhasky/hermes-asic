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


def test_reference_checksums_match_published_values():
    """The reference decoders' checksums against published check values, so a shared misreading of a CRC
    between program and reference cannot pass unnoticed."""
    from proto import peers as P
    assert P.crc16_usb(b"123456789") == 0xB4C8                      # CRC-16/USB catalogue check value
    assert P.crc8_maxim([0x02, 0x1C, 0xB8, 0x01, 0, 0, 0]) == 0xA2   # Maxim AN27 worked example
    msb_first = [(c >> (7 - i)) & 1 for c in b"123456789" for i in range(8)]
    assert P.can_crc15(msb_first) == 0x059E                          # CRC-15/CAN catalogue check value
    # CAN CRC-15 against plain polynomial long division of M(x) * x^15 by x^15+x^14+x^10+x^8+x^7+x^4+x^3+1
    import random
    rng = random.Random(5)
    for _ in range(50):
        bits = [rng.randrange(2) for _ in range(rng.randrange(1, 100))]
        rem = bits + [0] * 15
        gen = [1, 1, 0, 0, 0, 1, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1]
        for i in range(len(bits)):
            if rem[i]:
                for j, g in enumerate(gen):
                    rem[i + j] ^= g
        assert P.can_crc15(bits) == sum(b << (14 - i) for i, b in enumerate(rem[-15:]))


def test_example_word_budgets_are_accurate():
    """Every '; Budget  N words' header in examples/ matches the assembled size."""
    import pathlib
    import re
    from kairos.asm import assemble
    checked = 0
    for path in sorted((pathlib.Path(__file__).resolve().parent.parent / "examples").glob("*.kasm")):
        src = path.read_text()
        m = re.search(r"^; Budget\s+(\d+) words", src, re.M)
        if m:
            assert len(assemble(src).words) == int(m.group(1)), path.name
            checked += 1
    assert checked >= 15
