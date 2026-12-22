"""Small AVFX chunk helper; no game/plugin dependencies.

Known opaque buffers are never recursively parsed. Other payloads are tried as
nested chunks, a heuristic rather than a complete versioned schema. Inspect
ambiguous nodes with the current editor before authoring. Original padding and
unknown leaf bytes survive a read/write round trip. This module never writes a
file on its own. Ordinal paths preserve order among repeated same-tag chunks.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import struct

OPAQUE = {"Keys", "VDrw", "VIdx", "VEmt", "VNum", "Tex", "SdNm", "TLst", "MdNo", "MNO", "Cols", "Frms", "Clip", "Name"}

@dataclass
class Node:
    tag: str
    data: bytes = b""
    children: list["Node"] | None = None
    padding: bytes = b""

    def to_bytes(self):
        payload = b"".join(n.to_bytes() for n in self.children) if self.children is not None else self.data
        encoded = self.tag.encode("ascii")
        if not 1 <= len(encoded) <= 4 or any(not 32 <= c <= 126 for c in encoded):
            raise ValueError("AVFX tags require 1..4 printable ASCII characters")
        pad_size = -len(payload) % 4
        pad = self.padding if len(self.padding) == pad_size else bytes(pad_size)
        return encoded[::-1].ljust(4, b"\0") + struct.pack("<I", len(payload)) + payload + pad

    def get(self, tag):
        return next((n for n in self.children or [] if n.tag == tag), None)

    def all(self, tag):
        return [n for n in self.children or [] if n.tag == tag]

    def put(self, node):
        if self.children is None:
            self.children = []
        for i, child in enumerate(self.children):
            if child.tag == node.tag:
                self.children[i] = node
                return self
        self.children.append(node)
        return self

    def remove(self, *tags):
        self.children = [n for n in self.children or [] if n.tag not in tags]
        return self

    def value(self, fmt="i"):
        return struct.unpack("<" + fmt, self.data)[0]


def parse_sequence(data, depth=0):
    if depth > 128:
        raise ValueError("chunk nesting exceeds inspector depth limit")
    nodes, pos = [], 0
    while pos < len(data):
        if len(data)-pos < 8:
            raise ValueError("incomplete chunk header")
        raw_tag = data[pos:pos+4].rstrip(b"\0")[::-1]
        if not raw_tag or any(not 32 <= c <= 126 for c in raw_tag):
            raise ValueError("invalid AVFX chunk tag")
        tag = raw_tag.decode("ascii")
        size = struct.unpack_from("<I", data, pos+4)[0]
        end = pos + 8 + size
        padded_end = end + (-size % 4)
        if padded_end > len(data):
            raise ValueError("chunk payload/padding outside its container")
        payload = data[pos+8:end]
        node = Node(tag, payload, padding=data[end:padded_end])
        if payload and tag not in OPAQUE:
            try:
                node.children = parse_sequence(payload, depth+1)
            except ValueError:
                pass
        nodes.append(node)
        pos = padded_end
    return nodes


def parse_avfx(data):
    """Parse the exact bytes being hashed, including an in-memory ZIP member."""
    nodes = parse_sequence(data)
    if len(nodes) != 1 or nodes[0].tag != "AVFX":
        raise ValueError("expected one AVFX root chunk")
    if nodes[0].children is None:
        raise ValueError("AVFX root did not parse as a chunk container")
    return nodes[0]


def load(path):
    return parse_avfx(Path(path).read_bytes())


def walk(root, prefix=""):
    """Paths are root-relative: /Emit[0]/Pos[0]/Y[0]/Keys[0]."""
    counts = Counter()
    for child in root.children or []:
        index = counts[child.tag]; counts[child.tag] += 1
        path = prefix + f"/{child.tag}[{index}]"
        yield path, child
        yield from walk(child, path)


def leaf_map(root):
    return {p: n.data for p, n in walk(root) if n.children is None}


def integer(tag, value):
    return Node(tag, struct.pack("<i", value))


def floating(tag, value):
    return Node(tag, struct.pack("<f", value))


def container(tag, children):
    return Node(tag, children=children)
