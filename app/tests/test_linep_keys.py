"""Synthetic client-key exports. No live credentials or network access."""
import json
import traceback

import pytest

pytest.importorskip("linep.v0_2")
from services.linep_trunk import load_key


HEX = "ab" * 32


@pytest.mark.parametrize("data", [
    f"# legacy\nkey_id = 65535\nkey = {HEX}\nprevious_key=ignored\n",
    json.dumps({"key_id": 65535, "key": HEX.upper()}),
    "\ufeff  " + json.dumps({"key_id": 65535, "key": HEX, "enabled": True,
                             "device": "Prüfung"}, ensure_ascii=False, indent=2),
])
def test_read_client_key(tmp_path, data):
    path = tmp_path / "client.key"
    path.write_text(data, encoding="utf8")
    assert load_key(str(path)) == (65535, bytes.fromhex(HEX))


@pytest.mark.parametrize("data", [
    *[json.dumps({"key_id": value, "key": HEX}) for value in (0, -1, 65536, True, 1.0, "21", None)],
    *[json.dumps({"key_id": 21, "key": value}) for value in (None, [], 42, HEX[:-2], HEX + "ab", "xx" * 32)],
    json.dumps({"key_id": 21, "key": HEX, "enabled": False}),
    json.dumps([{"key_id": 21, "key": HEX}]),
    json.dumps({"key_id": 21, "key": HEX}) + "\n{}",
    '{"key_id":21,"key_id":22,"key":"' + HEX + '"}',
    '{"key_id":21,"key":"' + HEX + '","key":"' + HEX + '"}',
    '{"key_id":21,\nkey_id=21\nkey=' + HEX,
    "key_id=21\nkey_id=22\nkey=" + HEX,
    "key_id=21\nkey=" + HEX + "\nkey=" + HEX,
    "key_id=21\nkey=" + HEX[:-2],
    "key_id: 21\nkey (secret): " + HEX,
    "key_id=" + HEX + "\nkey=" + HEX,
])
def test_invalid_client_key_is_redacted(tmp_path, data):
    path = tmp_path / "client.key"
    path.write_text(data, encoding="utf8")
    with pytest.raises(ValueError, match="^Invalid LiNeP SL1 key file$") as exc:
        load_key(str(path))
    assert HEX not in "".join(traceback.format_exception(exc.value))
