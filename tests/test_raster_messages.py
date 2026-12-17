"""The layout of the messages between a raster layer in Python and its page.

`src/tests/raster-messages.test.ts` reads the same examples, so a change of the layout on
one side alone fails a test.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from lonboard.raster import EncodedImage
from lonboard.raster._messages import (
    ArraysReply,
    ArraysRequest,
    CancelRequest,
    EmptyReply,
    ErrorReply,
    ImageReply,
    ImageRequest,
    PageError,
    TileIndex,
    encode_reply,
    parse_message,
)
from lonboard.raster._source._base import TileArray, TileArrays, TileMask

EXAMPLES = json.loads((Path(__file__).parent / "raster_messages.json").read_text())
INDEX = TileIndex(x=1, y=2, z=3)

TWO_ARRAYS = TileArrays(
    width=2,
    height=1,
    arrays=(
        TileArray(
            name="red",
            data=np.array([[7, 8]], dtype=np.uint8),
            axes=("y", "x"),
            mask=TileMask(name="red-mask", data=np.array([[1, 0]], dtype=np.uint8)),
        ),
        TileArray(
            name="nir",
            data=np.array([[[1, 2]]], dtype=np.uint16),
            axes=(1, "y", "x"),
        ),
    ),
)


@pytest.mark.parametrize(
    ("example", "request_"),
    [
        ("image", ImageRequest(id="a", index=INDEX)),
        ("arrays", ArraysRequest(id="a", index=INDEX, arrays=("red", "nir"))),
    ],
)
def test_parse_a_request_for_a_tile(example, request_):
    message = {
        "id": "a",
        "kind": "raster-get-tile-data",
        "msg": EXAMPLES["requests"][example],
    }
    assert parse_message(message) == request_


@pytest.mark.parametrize(
    ("message", "parsed"),
    [
        ({"id": "a", "kind": "raster-get-tile-data-cancel"}, CancelRequest(id="a")),
        (
            {"kind": "raster-error", "message": "No WebGPU"},
            PageError(message="No WebGPU", report=None),
        ),
        (
            {"kind": "raster-error", "message": "Refused", "report": "The shader"},
            PageError(message="Refused", report="The shader"),
        ),
        ({"kind": "on-click"}, None),
        ("a text", None),
    ],
)
def test_parse_each_other_message(message, parsed):
    assert parse_message(message) == parsed


@pytest.mark.parametrize(
    "content",
    [
        {},
        {"type": "arrays", "index": {"x": 1, "y": 2, "z": 3}},
        {"type": "arrays", "index": {"x": 1, "y": 2, "z": 3}, "arrays": ["red", 1]},
        {"type": "image", "index": {"x": 1, "y": 2}},
    ],
)
def test_a_request_with_another_layout_is_an_error(content):
    message = {"id": "a", "kind": "raster-get-tile-data", "msg": content}
    with pytest.raises(ValueError, match="a layout that Python does not know"):
        parse_message(message)


@pytest.mark.parametrize(
    ("example", "reply"),
    [
        ("empty", EmptyReply()),
        ("image", ImageReply(EncodedImage(data=b"png", media_type="image/png"))),
        ("arrays", ArraysReply(TWO_ARRAYS)),
        ("error", ErrorReply("No such tile")),
    ],
)
def test_encode_a_reply(example, reply):
    content, _ = encode_reply("a", reply)
    assert content == {
        "id": "a",
        "kind": "raster-get-tile-data-response",
        "response": EXAMPLES["replies"][example],
    }


def test_the_bytes_of_a_mask_come_after_those_of_its_array():
    _, buffers = encode_reply("a", ArraysReply(TWO_ARRAYS))
    assert [buffer.tolist() for buffer in buffers] == EXAMPLES["replyBytes"]["arrays"]
