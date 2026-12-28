"""Exercise the live-host workload without launching Krita."""
from hashlib import sha256
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from scripts.krita_live.stress import _verify_png, stress


class Client:
    def __init__(self, run, fault=None):
        self.run, self.fault = run, fault
        self.opened = self.closed = self.cycle = 0
        self.samples = []

    def new(self, pattern, size):
        assert pattern == "stress"
        self.opened += 1
        self.size = size
        self.phase = "initial"
        self.image = np.full((size, size, 4), (10, 185, 75, 255), dtype=np.uint8)
        self.green = sha256(bytes((0, 255, 0, 128)) * size**2).hexdigest()
        self.red = sha256(bytes((0, 0, 255, 128)) * size**2).hexdigest()
        return self.inspect()

    def inspect(self):
        edited = self.phase in ("recolor", "redo")
        digest = sha256(self.image).hexdigest() if edited else "initial"
        result = dict(source="layer", source_sha=self.red, composite_sha=digest, active="patch" if edited else "other",
                      layers=2 + int(edited), masks=int(edited), patch_sha=self.green if edited else None,
                      selection_sha=None)
        if self.fault == "drift" and self.cycle > 1 and edited:
            result["composite_sha"] = "changed"
        if self.fault == "layer" and self.phase == "reset":
            result["layers"] += 1
        if self.fault == "source" and self.phase == "undo":
            result["source_sha"] = "changed"
        return result

    def call(self, domain, command, *args):
        if domain == "adjust":
            assert self.phase in ("initial", "reset") and args[args.index("--layer") + 1] == "layer"
            assert args[args.index("--name") + 1] == "QA result"
            self.phase = "recolor"
            self.cycle += 1
            return dict(uuid="patch", source_layer="layer", changed_pixels=self.size**2, undo_steps=2), 4.0
        if domain == "undo":
            assert args == ("--steps", "2")
            self.phase = {("recolor", "+undo"): "undo", ("undo", "+redo"): "redo",
                          ("export", "+undo"): "reset"}[self.phase, command]
            return dict(performed=1 if self.fault == "partial" else 2), 1.0
        assert (domain, command, self.phase) == ("file", "+export", "redo")
        assert len(args) == 2 and args[0] == "--path"
        dest = Path(args[1])
        assert dest.parent == self.run and not dest.exists()
        self.phase = "export"
        image = self.image if self.cycle % 2 else self.image[..., :3]
        if self.fault == "png":
            image = image.copy()
            image[0, 0, 0] += 1
        dest.write_bytes(cv2.imencode(".png", image)[1].tobytes())
        return dict(path=str(dest)), 2.0

    def memory(self):
        return 10_000 + 10 * self.cycle

    def record(self, row):
        assert self.phase == "reset"
        self.samples.append(row)

    def close(self):
        self.closed += 1


@pytest.mark.parametrize("cycles", [1, 100])
def test_stress_reuses_document_and_validates_every_cycle(tmp_path, cycles):
    client = Client(tmp_path)
    sentinel = tmp_path / "other.png"
    sentinel.write_bytes(b"other")
    summary = stress(client, cycles, 4)
    assert client.opened == client.closed == 1
    assert summary["cycles"] == len(client.samples) == cycles
    assert [r["cmd"] for r in client.samples] == ["+replace-color" if i % 2 == 0 else "+recolor" for i in range(cycles)]
    assert summary["parts_median_ms"] == dict(adjust=4, undo=1, redo=1, export=2, reset=1)
    memory = summary["private_bytes"]
    assert memory["after"] == memory["peak"] == memory["before"] + 10 * cycles
    assert memory["slope_per_cycle"] == (10 if cycles > 1 else None)
    if cycles == 100:
        assert summary["window"] == 10
        assert memory["last_median"] - memory["first_median"] == 900
    assert list(tmp_path.iterdir()) == [sentinel] and sentinel.read_bytes() == b"other"
    json.dumps([summary, client.samples], allow_nan=False)


@pytest.mark.parametrize("fault,match", [
    ("partial", "performed"), ("source", "source_sha"), ("png", "export pixels"),
    ("layer", "layers"), ("drift", "composite_sha"),
])
def test_stress_aborts_on_first_mismatch_and_closes_fixture(tmp_path, fault, match):
    client = Client(tmp_path, fault)
    with pytest.raises(RuntimeError, match=match):
        stress(client, 5, 4)
    assert client.closed == 1 and len(client.samples) == int(fault == "drift")
    assert bool(list(tmp_path.glob("*.png"))) == (fault == "png")


@pytest.mark.parametrize("cycles,size", [(0, 8), (-1, 8), (True, 8), (2, 0)])
def test_invalid_stress_parameters_do_not_create_documents(tmp_path, cycles, size):
    client = Client(tmp_path)
    with pytest.raises(ValueError):
        stress(client, cycles, size)
    assert client.opened == 0


def test_identical_pixels_in_disguised_bmp_fail_export_check(tmp_path):
    path = tmp_path / "result.png"
    image = np.full((4, 4, 3), (0, 255, 0), np.uint8)
    path.write_bytes(cv2.imencode(".bmp", image)[1].tobytes())
    digest = sha256(cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)).hexdigest()
    with pytest.raises(RuntimeError, match="PNG signature"):
        _verify_png(path, 4, digest)
