from pathlib import Path
from krita_relay.contract.wire import protocol
import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_wire_identical():
    assert (ROOT / 'cli/src/krita_relay/contract/wire/protocol.py').read_bytes() == (ROOT / 'bridge/krita_relay_bridge/protocol.py').read_bytes()


@pytest.mark.parametrize('value', [None, True, '123', float('nan'), float('inf')])
def test_deadline_is_required_finite_numeric(value):
    with pytest.raises(protocol.OpError, match='INVALID_PARAMS'):
        protocol.validate_deadline(value)


def test_json_lines_roundtrip():
    message = protocol.request('r', 'status', {}, 123.0)
    assert protocol.encode(message).endswith(b'\n')
    assert protocol.decode(protocol.encode(message)) == message
