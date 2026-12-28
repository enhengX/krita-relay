"""Transform and colorize masks must be rejected or tracked across recolor and export."""
from types import SimpleNamespace

import pytest

from krita_relay_bridge import protocol
from krita_relay_bridge.ops.common import node_uuid

from . import test_recolor_final_state
from .fakes import FakeNode, new_uuid

batch = test_recolor_final_state.batch
RED = bytes([0, 0, 255, 128])
BLUE = bytes([255, 0, 0, 255])


def _affine(dx=0.0, sx=1.0):
    return SimpleNamespace(
        m11=lambda: sx, m12=lambda: 0.0, m13=lambda: 0.0,
        m21=lambda: 0.0, m22=lambda: 1.0, m23=lambda: 0.0,
        m31=lambda: dx, m32=lambda: 0.0, m33=lambda: 1.0,
    )


def _add_mask(doc, parent, kind="transformmask", *, visible=True, xml="<transform_params/>", dx=0.0):
    mask = FakeNode(kind, kind, uuid=new_uuid(), bounds=(0, 0, 2, 1))
    mask.setVisible(visible)
    if kind == "transformmask":
        mask.toXML = lambda: xml
        mask.finalAffineTransform = lambda: _affine(dx=dx)
    parent.addChildNode(mask, None)
    doc.stack.done.clear()
    return mask


def _setup_flip(batch, *, visible=True, kind="transformmask"):
    batch.source._bounds = (0, 0, 2, 1)
    batch.source.pixels = RED + BLUE
    mask = _add_mask(batch.doc, batch.source, kind=kind, visible=visible)

    def project(x, y, w, h):
        pixels = [BLUE, RED] if kind == "transformmask" and mask.visible() else [RED, BLUE]
        for child in batch.source.childNodes():
            if child.type() == "transparencymask":
                weights = bytes(child.pixelData(0, 0, 2, 1))
                pixels = [p if weight else bytes(4) for p, weight in zip(pixels, weights)]
        return b"".join(pixels[x:x + w])

    batch.source.projectionPixelData = project
    return mask


@pytest.mark.parametrize("kind", ["transformmask", "colorizemask"])
def test_visible_source_transform_or_colorize_mask_rejected_before_write(batch, kind):
    _setup_flip(batch, visible=True, kind=kind)
    reply = batch.run()
    assert not reply["ok"] and reply["error"]["code"] == protocol.UNSUPPORTED_OPERATION
    assert not batch.doc.stack.done and not batch.attempts and batch.dest.read_bytes() == b"old"
    assert batch.doc.rootNode().childNodes() == [batch.source]
    assert reply["error"]["details"]["failed_effect"]["outcome"] == "not_applied"


@pytest.mark.parametrize("kind,risk", [("transformmask", "transform"), ("colorizemask", "colorize")])
def test_hidden_source_mask_is_flagged_and_blocks_batch_export(batch, kind, risk):
    _setup_flip(batch, visible=False, kind=kind)
    reply = batch.run()
    assert not reply["ok"] and not batch.attempts and batch.dest.read_bytes() == b"old"
    details = reply["error"]["details"]
    assert details["failed_step"] == 3 and details["completed"] == 2
    edit = details["results"][0]
    assert edit["composite_check_required"] and risk in edit["composite_risks"]
    assert details["failed_effect"]["phase"] == "check_composite"


@pytest.mark.parametrize("change", ["enable", "bounds", "position", "xml", "affine", "remove"])
def test_hidden_source_transform_mask_change_during_attach_fails_recheck(batch, change):
    mask = _setup_flip(batch, visible=False, kind="transformmask")
    pos = SimpleNamespace(x=lambda: 0, y=lambda: 0)
    mask.position = lambda: pos

    def events():
        if len(batch.source.childNodes()) == 2 and not changed:
            changed.append(change)
            if change == "enable":
                mask.setVisible(True)
            elif change == "bounds":
                mask._bounds = (1, 0, 2, 1)
            elif change == "position":
                mask.position = lambda: SimpleNamespace(x=lambda: 1, y=lambda: 0)
            elif change == "xml":
                mask.toXML = lambda: "<transform_params moved='1'/>"
            elif change == "affine":
                mask.finalAffineTransform = lambda: _affine(dx=1.0)
            elif change == "remove":
                mask.remove()

    changed = []
    batch.ctx.process_events = events
    reply = batch.run()
    assert changed == [change] and not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    details = reply["error"]["details"]
    assert details["failed_step"] == 1
    assert details["failed_effect"]["phase"] == ("attach_source_mask" if change == "remove" else "recheck_attachments")


@pytest.mark.parametrize("kind,risk", [("transformmask", "transform"), ("colorizemask", "colorize")])
def test_parent_group_mask_flags_risk_and_blocks_export(batch, kind, risk):
    batch.doc.rootNode()._children.clear()
    group = FakeNode("Group", "grouplayer", uuid=new_uuid(), children=[batch.source])
    group.layerStyleToAsl = lambda: ""
    batch.doc.rootNode().addChildNode(group, None)
    _add_mask(batch.doc, group, kind=kind, visible=True)
    reply = batch.run()
    assert not reply["ok"] and not batch.attempts and batch.dest.read_bytes() == b"old"
    details = reply["error"]["details"]
    assert details["failed_step"] == 3
    edit = details["results"][0]
    assert edit["composite_check_required"] and risk in edit["composite_risks"]


@pytest.mark.parametrize("change", ["disable", "xml", "affine", "remove"])
def test_parent_group_transform_mask_change_during_attach_stops_batch(batch, change):
    batch.doc.rootNode()._children.clear()
    group = FakeNode("Group", "grouplayer", uuid=new_uuid(), children=[batch.source])
    group.layerStyleToAsl = lambda: ""
    batch.doc.rootNode().addChildNode(group, None)
    mask = _add_mask(batch.doc, group, kind="transformmask", visible=True)
    changed = []

    def events():
        if len(batch.source.childNodes()) == 1 and not changed:
            changed.append(change)
            if change == "disable":
                mask.setVisible(False)
            elif change == "xml":
                mask.toXML = lambda: "<transform_params moved='1'/>"
            elif change == "affine":
                mask.finalAffineTransform = lambda: _affine(dx=2.0)
            elif change == "remove":
                mask.remove()

    batch.ctx.process_events = events
    reply = batch.run()
    assert changed == [change] and not reply["ok"]
    assert not batch.attempts and batch.dest.read_bytes() == b"old"
    assert reply["error"]["details"]["failed_step"] == 1
    assert reply["error"]["details"]["failed_effect"]["phase"] == "recheck_attachments"


def test_unrelated_sibling_transform_mask_does_not_block_normal_recolor(batch):
    sibling = FakeNode("Other", uuid=new_uuid(), bounds=(2, 2, 1, 1), pixels=BLUE)
    sibling.layerStyleToAsl = lambda: ""
    batch.doc.rootNode().addChildNode(sibling, None)
    _add_mask(batch.doc, sibling, kind="transformmask", visible=True)
    reply = batch.run()
    assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]
    edit = reply["result"]["results"][0]
    assert edit["composite_risks"] == [] and edit["composite_check_required"] is False
    assert node_uuid(batch.doc.activeNode()) == edit["uuid"]


def test_animated_source_is_flagged_and_blocks_batch_export(batch):
    batch.source.animated = lambda: True
    reply = batch.run()
    assert not reply["ok"] and not batch.attempts and batch.dest.read_bytes() == b"old"
    details = reply["error"]["details"]
    assert details["failed_step"] == 3 and details["completed"] == 2
    edit = details["results"][0]
    assert edit["composite_check_required"] and "animated" in edit["composite_risks"]
    assert details["failed_effect"]["phase"] == "check_composite"


def test_non_animated_source_exports_normally(batch):
    batch.source.animated = lambda: False
    reply = batch.run()
    assert reply["ok"] and batch.dest.read_bytes() == batch.written[-1]
    edit = reply["result"]["results"][0]
    assert edit["composite_risks"] == [] and edit["composite_check_required"] is False
