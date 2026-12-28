"""Repeated native edits and history traversal on one disposable illustration."""
from hashlib import sha256
from statistics import linear_regression, median
from time import perf_counter
from uuid import uuid4

import cv2
import numpy as np


def _check(snapshot, phase, **expected):
    for key, value in expected.items():
        if key not in snapshot or snapshot[key] != value:
            raise RuntimeError(f"{phase}: unexpected {key}, expected {value!r}, got {snapshot.get(key)!r}")


def _verify_png(path, size, digest):
    # imdecode also accepts TIFF and BMP files with a misleading suffix.
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("Missing PNG signature")
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    del data
    if image is None or image.dtype != np.uint8 or image.shape not in ((size, size, 3), (size, size, 4)):
        raise RuntimeError("Stress export was not a full-size 8-bit color PNG")
    if image.shape[2] == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
    if sha256(image).hexdigest() != digest:
        raise RuntimeError("Stress export pixels differ from the edited canvas")


def _history(client, command, phase, expected):
    result, elapsed = client.call("undo", command, "--steps", "2")
    _check(result, phase, performed=2)
    _check(client.inspect(), phase, **expected)
    return elapsed


def _trend(values, window):
    return {
        "first_median": median(values[:window]),
        "last_median": median(values[-window:]),
        "slope_per_cycle": linear_regression(range(len(values)), values).slope if len(values) > 1 else None,
    }


def stress(client, cycles, size):
    """Measure one complete edit/undo/redo/export/undo cycle per sample."""
    if type(cycles) is not int or cycles < 1 or type(size) is not int or size < 1:
        raise ValueError("cycles and size must be positive integers")
    samples, memory, timings = [], [], []
    start = client.new("stress", size)
    try:
        red = sha256(bytes((0, 0, 255, 128)) * size**2).hexdigest()
        green = sha256(bytes((0, 255, 0, 128)) * size**2).hexdigest()
        source = start["source"]
        unchanged = dict(source=source, source_sha=red, selection_sha=None)
        baseline = dict(unchanged, composite_sha=start["composite_sha"], layers=2, masks=0, patch_sha=None)
        _check(start, "initial", **baseline)
        before = client.memory()
        composite = None
        for cycle in range(1, cycles + 1):
            command = "+replace-color" if cycle % 2 else "+recolor"
            # Undo may leave an unrelated layer active. Always address the
            # original, still-live paint device by its layer UUID.
            path = client.run / f"stress-{uuid4().hex}.png"
            started = perf_counter()
            result, adjust = client.call("adjust", command, "--layer", source, "--name", "QA result",
                                         "--source-color", "#FF0000", "--target-color", "#00FF00")
            _check(result, "recolor", source_layer=source, changed_pixels=size**2, undo_steps=2)
            current = client.inspect()
            if composite is None:
                composite = current["composite_sha"]
                if composite == baseline["composite_sha"]:
                    raise RuntimeError("Recolor did not change the composite")
            edited = dict(unchanged, composite_sha=composite, layers=3, masks=1, patch_sha=green)
            _check(current, "recolor", active=result["uuid"], **edited)
            undo = _history(client, "+undo", "undo", baseline)
            redo = _history(client, "+redo", "redo", edited)
            exported, export = client.call("file", "+export", "--path", str(path))
            _check(exported, "export", path=str(path))
            _verify_png(path, size, composite)
            path.unlink()
            reset = _history(client, "+undo", "reset", baseline)
            elapsed = round((perf_counter() - started) * 1000, 3)
            private = client.memory()
            parts = dict(adjust=adjust, undo=undo, redo=redo, export=export, reset=reset)
            client.record(dict(mode="stress", cycle=cycle, size=size, cmd=command, ms=elapsed, parts_ms=parts,
                               private_bytes=private, composite_sha=composite))
            samples.append(elapsed)
            memory.append(private)
            timings.append(parts)
        window = min(10, max(1, cycles // 2))
        times = _trend(samples, window)
        return dict(cycles=cycles, size=size, window=window, elapsed_s=round(sum(samples) / 1000, 3),
                    median_ms=median(samples), first_median_ms=times["first_median"],
                    last_median_ms=times["last_median"], slope_ms_per_cycle=times["slope_per_cycle"],
                    parts_median_ms={key: median(t[key] for t in timings) for key in timings[0]},
                    private_bytes=dict(before=before, peak=max(before, *memory), after=memory[-1],
                                       **_trend(memory, window)))
    finally:
        client.close()
