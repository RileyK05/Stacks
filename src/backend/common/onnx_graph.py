"""Rewrite exact Gelu nodes so a GPU provider can run the whole graph.

The embedding model's export uses the standard `Gelu` operator (opset 20+).
DirectML does not implement it, so ONNX Runtime ran all 22 of them on the
CPU, copying each layer's activations off the GPU and back: that kept about
four cores busy for a GPU that was otherwise idle. `Gelu(x)` with
`approximate="none"` is exactly `0.5 * x * (1 + erf(x / sqrt(2)))`, and
DirectML runs `Erf`, `Mul` and `Add`.

This edits the ONNX protobuf directly rather than through the `onnx`
package, which the app would otherwise bundle for this one rewrite. Only
the graph's node and initializer lists are touched; every other field is
copied byte for byte, including the initializers' external-data references,
so the rewritten graph is a small file beside the original that reads the
same weights file.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass

_VARINT, _FIXED64, _BYTES, _FIXED32 = 0, 1, 2, 5
# ONNX protobuf field numbers (onnx/onnx.proto3).
_MODEL_GRAPH = 7
_GRAPH_NODE, _GRAPH_INITIALIZER = 1, 5
_NODE_INPUT, _NODE_OUTPUT, _NODE_NAME, _NODE_OP_TYPE = 1, 2, 3, 4
_NODE_ATTRIBUTE, _NODE_DOMAIN = 5, 7
_ATTRIBUTE_NAME, _ATTRIBUTE_S = 1, 4
_TENSOR_DATA_TYPE, _TENSOR_NAME, _TENSOR_RAW_DATA = 2, 8, 9
_FLOAT = 1
_PREFIX = "stacks_gelu"


@dataclass(frozen=True)
class _Field:
    number: int
    raw: bytes  # the whole field: key and value
    value: bytes | int


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(data):
            raise ValueError("truncated protobuf varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("malformed protobuf varint")


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        low = value & 0x7F
        value >>= 7
        if value:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def _fields(data: bytes) -> list[_Field]:
    fields: list[_Field] = []
    pos = 0
    while pos < len(data):
        start = pos
        key, pos = _read_varint(data, pos)
        number, wire = key >> 3, key & 7
        value: bytes | int
        if wire == _VARINT:
            value, pos = _read_varint(data, pos)
        elif wire == _FIXED64:
            value, pos = data[pos : pos + 8], pos + 8
        elif wire == _BYTES:
            length, pos = _read_varint(data, pos)
            value, pos = data[pos : pos + length], pos + length
        elif wire == _FIXED32:
            value, pos = data[pos : pos + 4], pos + 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
        if pos > len(data):
            raise ValueError("truncated protobuf field")
        fields.append(_Field(number, data[start:pos], value))
    return fields


def bytes_field(number: int, value: bytes) -> bytes:
    return _varint(number << 3 | _BYTES) + _varint(len(value)) + value


def int_field(number: int, value: int) -> bytes:
    return _varint(number << 3 | _VARINT) + _varint(value)


def node(op_type: str, inputs: list[str], outputs: list[str], name: str) -> bytes:
    """A NodeProto in the default (ai.onnx) domain."""
    return (
        b"".join(bytes_field(_NODE_INPUT, value.encode()) for value in inputs)
        + b"".join(bytes_field(_NODE_OUTPUT, value.encode()) for value in outputs)
        + bytes_field(_NODE_NAME, name.encode())
        + bytes_field(_NODE_OP_TYPE, op_type.encode())
    )


def scalar(name: str, value: float) -> bytes:
    """A float32 scalar TensorProto."""
    return (
        int_field(_TENSOR_DATA_TYPE, _FLOAT)
        + bytes_field(_TENSOR_NAME, name.encode())
        + bytes_field(_TENSOR_RAW_DATA, struct.pack("<f", value))
    )


def _text(fields: list[_Field], number: int) -> list[str]:
    return [
        field.value.decode()
        for field in fields
        if field.number == number and isinstance(field.value, bytes)
    ]


def _is_exact_gelu(fields: list[_Field]) -> bool:
    if _text(fields, _NODE_OP_TYPE) != ["Gelu"]:
        return False
    if _text(fields, _NODE_DOMAIN) not in ([], [""], ["ai.onnx"]):
        return False
    for field in fields:
        if field.number != _NODE_ATTRIBUTE or not isinstance(field.value, bytes):
            continue
        attribute = _fields(field.value)
        if _text(attribute, _ATTRIBUTE_NAME) == ["approximate"]:
            mode = [f.value for f in attribute if f.number == _ATTRIBUTE_S]
            if mode not in ([], [b"none"]):
                return False
    return True


def rewrite_exact_gelu(model: bytes) -> tuple[bytes, int]:
    """(model bytes, nodes rewritten). Unchanged bytes when there are none."""
    top = _fields(model)
    graphs = [field for field in top if field.number == _MODEL_GRAPH]
    if len(graphs) != 1 or not isinstance(graphs[0].value, bytes):
        raise ValueError("an ONNX model has exactly one graph")
    graph = bytearray()
    count = 0
    for field in _fields(graphs[0].value):
        if field.number != _GRAPH_NODE or not isinstance(field.value, bytes):
            graph += field.raw
            continue
        parts = _fields(field.value)
        if not _is_exact_gelu(parts):
            graph += field.raw
            continue
        (x,), (y,) = _text(parts, _NODE_INPUT), _text(parts, _NODE_OUTPUT)
        p = f"{_PREFIX}_{count}"
        for replacement in (
            node("Mul", [x, f"{_PREFIX}_inv_sqrt2"], [f"{p}_scaled"], f"{p}_scale"),
            node("Erf", [f"{p}_scaled"], [f"{p}_erf"], f"{p}_erf"),
            node("Add", [f"{p}_erf", f"{_PREFIX}_one"], [f"{p}_plus"], f"{p}_plus"),
            node("Mul", [x, f"{p}_plus"], [f"{p}_xmul"], f"{p}_xmul"),
            node("Mul", [f"{p}_xmul", f"{_PREFIX}_half"], [y], f"{p}_half"),
        ):
            graph += bytes_field(_GRAPH_NODE, replacement)
        count += 1
    if not count:
        return model, 0
    for name, value in (
        ("inv_sqrt2", 1 / math.sqrt(2)),
        ("one", 1.0),
        ("half", 0.5),
    ):
        graph += bytes_field(_GRAPH_INITIALIZER, scalar(f"{_PREFIX}_{name}", value))
    out = bytearray()
    for field in top:
        if field is graphs[0]:
            out += bytes_field(_MODEL_GRAPH, bytes(graph))
        else:
            out += field.raw
    return bytes(out), count
