"""The messages between a raster layer in Python and the same layer in the page.

`parse_message` reads each message of the page, and `encode_reply` writes each
reply, so no other code knows the layout of the JSON. The page has the same messages in
`src/model/layer/raster/messages.ts`. The examples in `tests/raster_messages.json` are
the layout, and the tests of both sides read them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Mapping

    from numpy.typing import NDArray

    from lonboard.raster._models import EncodedImage
    from lonboard.raster._source import TileArrays


class MessageKind(StrEnum):
    """The kind of a message."""

    PAGE_ERROR = "raster-error"
    """An error of the page."""

    TILE_CANCEL = "raster-get-tile-data-cancel"
    """The page does not need the reply to a request for a tile any more."""

    TILE_REPLY = "raster-get-tile-data-response"
    """The reply of Python to a request for a tile."""

    TILE_REQUEST = "raster-get-tile-data"
    """A request of the page for a tile."""


@dataclass(frozen=True)
class TileIndex:
    """The position of a tile in the tile grid of a layer."""

    x: int
    """The column of the tile."""

    y: int
    """The row of the tile."""

    z: int
    """The level of the tile in the grid, the coarsest level first."""


@dataclass(frozen=True)
class ImageRequest:
    """The page asks for the image of a tile, which a callback renders.

    The page sends this for a layer with no shader: its `_shader` is `None`.
    """

    id: str
    """The identifier of the request, which its reply has too."""

    index: TileIndex
    """The position of the tile."""


@dataclass(frozen=True)
class ArraysRequest:
    """The page asks for arrays of a tile, which its shader reads.

    The page sends this for a layer of an expression: its `_shader` has the shader.
    """

    id: str
    """The identifier of the request, which its reply has too."""

    index: TileIndex
    """The position of the tile."""

    arrays: tuple[str, ...]
    """The name of each array that the page asks for. The reply has no other array.

    These are the names of `rx.input`, which the source gives to its arrays, such as
    `cog-0`. The shader in the page has them from the expression.
    """


@dataclass(frozen=True)
class CancelRequest:
    """The page does not need the reply to a request any more."""

    id: str
    """The identifier of the request."""


@dataclass(frozen=True)
class PageError:
    """An error of the page, which the map shows."""

    message: str
    """The text of the error."""

    report: str | None
    """What a bug report needs, for an error that is a bug of raster-expr."""


TileRequest = ImageRequest | ArraysRequest
"""A request for a tile, which gets one `TileReply`."""

PageMessage = TileRequest | CancelRequest | PageError
"""A message that the page sends."""


@dataclass(frozen=True)
class EmptyReply:
    """A tile with nothing to draw."""


@dataclass(frozen=True)
class ImageReply:
    """The image of a tile."""

    image: EncodedImage
    """The image, which the page draws."""


@dataclass(frozen=True)
class ArraysReply:
    """The arrays of a tile that the page asked for."""

    tile: TileArrays
    """The size of the tile, and each array with its mask."""


@dataclass(frozen=True)
class ErrorReply:
    """The error of a request."""

    error: str
    """The text of the error."""


TileReply = EmptyReply | ImageReply | ArraysReply | ErrorReply
"""The reply to a request for a tile."""


def parse_message(message: object) -> PageMessage | None:  # noqa: PLR0911
    """Return a message of the page, or `None` for a message of another kind.

    Raises:
        ValueError: If a message of a raster layer does not have its layout.

    """
    if not isinstance(message, dict):
        return None

    match message:
        # The page asks for the image of a tile.
        case {
            "kind": MessageKind.TILE_REQUEST,
            "id": str(request_id),
            "msg": {"type": "image", "index": index},
        }:
            return ImageRequest(id=request_id, index=_parse_index(index))

        # The page asks for arrays of a tile.
        case {
            "kind": MessageKind.TILE_REQUEST,
            "id": str(request_id),
            "msg": {"type": "arrays", "index": index, "arrays": [*names]},
        } if all(isinstance(name, str) for name in names):
            return ArraysRequest(
                id=request_id,
                index=_parse_index(index),
                arrays=tuple(names),
            )

        # The page does not need a tile any more.
        case {"kind": MessageKind.TILE_CANCEL, "id": str(request_id)}:
            return CancelRequest(id=request_id)

        # An error that is a bug, with its report.
        case {
            "kind": MessageKind.PAGE_ERROR,
            "message": str(text),
            "report": str(report),
        }:
            return PageError(message=text, report=report)

        # Each other error.
        case {"kind": MessageKind.PAGE_ERROR, "message": str(text)} if (
            "report" not in message
        ):
            return PageError(message=text, report=None)

        # A message of a raster layer with another layout: a bug of Lonboard.
        case {"kind": kind} if kind in (
            MessageKind.PAGE_ERROR,
            MessageKind.TILE_CANCEL,
            MessageKind.TILE_REQUEST,
        ):
            raise _layout_err(message)

        # A message of another part of Lonboard.
        case _:
            return None


def _parse_index(index: object) -> TileIndex:
    """Return the position of a tile."""
    match index:
        case {"x": int(x), "y": int(y), "z": int(z)}:
            return TileIndex(x=x, y=y, z=z)
        case _:
            raise _layout_err(index)


def _layout_err(message: object) -> ValueError:
    """Return the error of a message that does not have its layout."""
    return ValueError(
        f"The page sent a message with a layout that Python does not know: {message!r}",
    )


def encode_reply(
    request_id: str,
    reply: TileReply,
) -> tuple[Mapping[str, Any], list[Any]]:
    """Return the JSON of a reply, and its buffers.

    The buffers of arrays are views of their bytes, with no copy: the bytes of each
    array, and then those of its mask if it has one, in the order of `arrays`.
    """
    response: dict[str, Any]
    buffers: list[Any] = []
    match reply:
        # A tile with nothing to draw.
        case EmptyReply():
            response = {"type": "empty"}

        # The image of a callback.
        case ImageReply(image=image):
            response = {"type": "encoded-image", "media_type": image.media_type}
            buffers.append(image.data)

        # The arrays of an expression.
        case ArraysReply(tile=tile):
            arrays = []
            for array in tile.arrays:
                mask = array.mask
                arrays.append(
                    {
                        "name": array.name,
                        "dtype": array.data.dtype.name,
                        "axes": list(array.axes),
                        "mask": None if mask is None else mask.name,
                    },
                )
                buffers.append(_bytes_of(array.data))
                if mask is not None:
                    buffers.append(_bytes_of(mask.data))

            response = {
                "type": "arrays",
                "width": tile.width,
                "height": tile.height,
                "arrays": arrays,
            }

        # An error, which the page writes to its console.
        case ErrorReply(error=error):
            response = {"type": "error", "error": error}

    return {
        "id": request_id,
        "kind": MessageKind.TILE_REPLY,
        "response": response,
    }, buffers


def _bytes_of(array: NDArray[Any]) -> NDArray[np.uint8]:
    """Return the bytes of a C-contiguous array as a flat array, with no copy."""
    # Jupyter measures a buffer with `len()`, which is the count of bytes only for a
    # flat array of bytes. With that count, it sends a large buffer with no copy.
    return np.frombuffer(array, dtype=np.uint8)
