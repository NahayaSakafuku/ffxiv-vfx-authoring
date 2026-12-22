"""Read configured emission and inheritance fields, without simulating playback."""
import math
import struct


COORDINATES = {
    0: "InitialPosition", 1: "InitialPosition_WithOptions", 2: "AllAlways", 3: "AllInitial",
    4: "AllAlways_NoPosition", 5: "AllInitial_NoPosition", 6: "None", 7: "WithOptions_NoPosition",
}
COLORS = {0: "None", 1: "Initial", 2: "Always"}


def field(node, tag, fmt="i"):
    """Never turn an absent, ambiguous or unreadable setting into a numeric zero."""
    matches = node.all(tag)
    if len(matches) != 1 or len(matches[0].data) != 4:
        return None
    value = matches[0].value(fmt)
    return value if math.isfinite(value) else None


def life(node):
    definitions = node.all("Life")
    if len(definitions) != 1:
        return None
    block = definitions[0]
    if block.data == bytes([255]) * 4:
        return dict(raw=-1)
    if not block.children:
        return None
    return dict(Val=field(block, "Val", "f"), ValR=field(block, "ValR", "f"), Type=field(block, "Type"))


def curve(node, name):
    matches = node.all(name)
    if len(matches) != 1:
        return None
    block = matches[0]
    buffers = block.all("Keys")
    count = field(block, "KeyC")
    if (len(buffers) != 1 or count is None or not 0 <= count <= 127
            or len(buffers[0].data) != 16 * count):
        return None
    keys = []
    for time, mode, left, right, value in struct.iter_unpack("<hHfff", buffers[0].data):
        if not all(math.isfinite(x) for x in (left, right, value)):
            return None
        keys.append(dict(time=time, interpolation=mode, value=value))
    return dict(keys=keys, BvPr=field(block, "BvPr"), BvPo=field(block, "BvPo"), RanT=field(block, "RanT"))


def describe_emitter(emitter, particles, children, targets):
    """Use the audited logical rows. A disabled prefix must not shift the child index."""
    kind = field(emitter, "EVT")
    report = dict(EVT=kind, ClCn=field(emitter, "ClCn"), Life=life(emitter),
                  LpSt=field(emitter, "LpSt"), LpEd=field(emitter, "LpEd"),
                  curves={tag: curve(emitter, tag) for tag in ("CrC", "CrCR", "CrI", "CrIR")},
                  links=[])
    for group, table in (("Ptcl", particles), ("Emit", children)):
        for path, row in table.entries():
            values = {tag: field(row, tag) for tag in (
                "bEnb", "TgtB", "CrPr", "CrTm", "CrCn", "StFr", "bStN", "GenD", "bGD",
                "PICd", "PICo", "ICbS", "ICbR", "ICbP", "ICbB", "IPbV", "IPbL", "bOvr", "OvrV", "OvrR")}
            mode = {0: "periodic", 1: "birth", 2: "end"}.get(values["CrTm"]) if kind == 0 else None
            count_source = None
            if mode:
                count_source = "CrC" if mode == "periodic" else "CrCn"
            idx = values["TgtB"]
            target = targets[group][idx] if idx is not None and 0 <= idx < len(targets[group]) else None
            report["links"].append(dict(path=path, target_group=group, mode=mode, count_source=count_source,
                coordinate_mode=COORDINATES.get(values["PICd"]), color_mode=COLORS.get(values["PICo"]),
                fields=values, target_life=life(target) if target else None,
                RBDT=field(target, "RBDT") if target else None))
    return report
