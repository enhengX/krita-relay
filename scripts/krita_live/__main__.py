"""Windows Krita integration tests. See tests/README.md for the host contract."""
import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sys
import traceback

from .client import Client, require
from .fixtures import cache_fixtures, stage_fixtures
from .portable import ROOT, portable_krita
from .stress import stress, _verify_png

# Sample a broad blue band in the art and gold foliage in the photograph.
COLORS = {"anime": "#0099FF", "layers": "#0099FF", "large": "#0099FF",
          "portrait": "#0077FF", "impasto": "#0088FF", "photo": "#FFAA00"}
SCENES = ("smoke", "narrow", "anime", "portrait", "impasto", "photo", "soft", "layers", "complex", "large", "flip-close")


def inputs(cases):
    return {"anime" if c in ("layers", "stress", "large") else c for c in cases if c in COLORS or c == "stress"}


def edited_scene(client, case, size, start):
    target = client.run / f"{case}-result.png"
    params = dict(source_color=COLORS.get(case, "#FF0000"), target_color="#00FF00", name="QA result")
    expected_refusal = case == "complex"
    if case in ("soft", "complex"):
        params["use_selection"] = True
    if case in COLORS:
        params["tolerance"] = 35
    if case == "narrow":
        params.update(source_color="#31C3FF", tolerance=1e-5)
    command = "+recolor" if case in COLORS or case == "narrow" else "+replace-color"
    if expected_refusal:
        steps = [dict(domain="adjust", command=command, params=params),
                 dict(domain="file", command="+export", params=dict(path=str(target)))]
        reply, elapsed = client.invoke("batch", "--steps", json.dumps(steps))
        require(not reply["ok"] and not target.exists(), "Unsafe filter composite was exported")
        details = reply["error"]["details"]
        require(details["failed_step"] == 2 and details["completed"] == 1, str(reply))
        failure = details["failed_effect"]
        require(failure["phase"] == "check_composite" and failure["outcome"] == "not_applied"
                and failure["business_sent"] is False, f"Unexpected export failure: {failure}")
        result = details["results"][0]
        require("filter" in result["composite_risks"] and result["composite_check_required"], str(reply))
    else:
        args = []
        for key, value in params.items():
            args.append("--" + key.replace("_", "-"))
            if value is not True:
                args.append(str(value))
        result, elapsed = client.call("adjust", command, *args)
    after = client.inspect()
    count, steps = result["changed_pixels"], result["undo_steps"]
    require(0 < count <= size**2 and steps in (1, 2), str(result))
    require(result["source_layer"] == start["source"] and after["active"] == result["uuid"], "Wrong active layer")
    require(after["layers"] == start["layers"] + 1 and after["masks"] == start["masks"] + steps - 1,
            "Unexpected attachment count")
    require(after["patch_sha"] and after["composite_sha"] != start["composite_sha"], "No visible change")
    for field in ("selection_sha", "source_sha", "source", "size", "depth", "filters", "groups"):
        require(after[field] == start[field], f"Unexpected change in {field}")
    if case in ("smoke", "narrow"):
        require(count == size**2 and after["composite_sha"] == sha256(b"\x00\xff\x00\xff" * size**2).hexdigest(),
                "Unexpected opaque pixels")
    if case == "soft":
        row = bytes((0, 255, 0, 128, 0, 0, 255, 128, 0, 128, 127, 128, 0, 64, 191, 128))
        require(after["selection_sha"] and steps == 2 and count == 3 * size**2 // 4 and
                after["composite_sha"] == sha256(row * (size**2 // 4)).hexdigest(), "Unexpected selection blend")
    export_ms = None
    if not expected_refusal:
        _, export_ms = client.call("file", "+export", "--path", str(target))
        _verify_png(target, size, after["composite_sha"])
    history = {}
    for action, expected in (("+undo", start), ("+redo", after)):
        status, history[action] = client.call("undo", action, "--steps", str(steps))
        require(status["performed"] == steps, "Incomplete history operation")
        current = client.inspect()
        for field in ("source_sha", "composite_sha", "layers", "groups", "masks", "filters", "selection_sha", "patch_sha"):
            require(current[field] == expected[field], f"{case} {action} changed {field}")
    return dict(case=case, command=command, size=size, changed=count, steps=steps, edit_ms=elapsed,
                export_ms=export_ms, export_blocked=expected_refusal, history_ms=history,
                composite_sha=after["composite_sha"], source_sha=start["source_sha"],
                private_bytes=client.memory(), layers=start["layers"], masks=start["masks"], groups=start["groups"])


def sample_layers(client, start):
    points = start["samples"]
    require(len(points) == 16, "Incomplete host samples")
    steps = [dict(domain="canvas", command="+sample-color", layer=start["source"],
                  params=dict(x=p["x"], y=p["y"])) for p in points]
    batch, ms = client.call("batch", "--steps", json.dumps(steps))
    require(batch["completed"] == len(points) and batch["undo_steps"] == 0, "Incomplete read-only batch")
    for point, sample in zip(points, batch["results"], strict=True):
        require(sample["document_id"] == client.doc_id and sample["layer"] == start["source"]
                and sample["region"] == dict(x=point["x"], y=point["y"], width=1, height=1)
                and sample["rgba"] == point["rgba"]
                and sample["color"] == "#" + bytes(point["rgba"][:3]).hex().upper(),
                f"Unexpected sample at ({point['x']}, {point['y']})")
    return ms


def flip_close(client):
    """Close on the first probe turn after the flip, before Krita's layer timer fires."""
    checks = []
    for fixture in ("soft", "smoke"):
        for axis in ("horizontal", "vertical"):
            start = client.new(fixture, 256)
            try:
                selected = fixture == "soft"
                require(bool(start["selection_sha"]) == selected, "Unexpected selection state")
                result, ms = client.call("geometry", "+orient", "--flip", axis)
            finally:
                # No inspection or delay here. The close acknowledgement comes
                # after the native timer has had a chance to run.
                client.close()
            require(result["undo_steps"] == (3 if selected else 1), "Unexpected flip history")
            checks.append(dict(axis=axis, selection=selected, edit_ms=ms))
    record = dict(case="flip-close", checks=checks)
    client.record(record)
    return record


def scene(client, case):
    size = 8192 if case == "large" else 256 if case in ("smoke", "narrow") else 4096
    start = client.new(case, size)
    try:
        if case == "layers":
            require(start["layers"] == 64 and start["groups"] == 7, "Did not reopen the layered KRA")
            batch_ms = sample_layers(client, start)
        if case == "complex":
            require(start["groups"] and start["filters"] and start["masks"] and start["selection_sha"],
                    "Incomplete test document")
        record = edited_scene(client, case, size, start)
        if case == "layers":
            record["batch_16_samples_ms"] = batch_ms
        client.record(record)
        return record
    finally:
        client.close()


def check_growth(report, limit):
    slope = report["private_bytes"]["slope_per_cycle"]
    if slope is not None:
        report["growth_mib_per_cycle"] = slope / (1024 ** 2)
    if limit is not None:
        report["limit_mib_per_cycle"] = limit
        require(slope is not None and report["growth_mib_per_cycle"] <= limit,
                f"Krita private memory grew faster than {limit:g} MiB per cycle")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable", type=Path, required=True, help="Trusted portable Krita 5 directory or ZIP")
    parser.add_argument("--output", type=Path, required=True, help="Empty run directory outside the portable tree")
    parser.add_argument("--fixtures", type=Path, default=ROOT / ".local/live-qa/fixtures")
    parser.add_argument("--download", action="store_true", help="Fetch missing hash-pinned reference images")
    parser.add_argument("--suite", choices=["smoke", "scenes", "stress", "all"], default="smoke")
    parser.add_argument("--only", choices=SCENES, help="Run one scene instead of a suite")
    parser.add_argument("--cycles", type=int, default=100)
    parser.add_argument("--size", type=int, choices=(256, 1024, 2048, 4096), default=1024, help="Stress canvas edge")
    parser.add_argument("--max-growth-mib-per-cycle", type=float, help="Fail if the stress private-byte slope exceeds this limit")
    args = parser.parse_args(argv)
    if args.cycles < 1:
        parser.error("--cycles must be positive")
    cases = (args.only,) if args.only else {
        "smoke": ("smoke",), "scenes": SCENES, "stress": ("stress",), "all": (*SCENES, "stress"),
    }[args.suite]
    limit = args.max_growth_mib_per_cycle
    if limit is not None:
        if not isfinite(limit) or limit < 0:
            parser.error("the memory growth limit must be finite and nonnegative")
        if "stress" not in cases or args.cycles < 2:
            parser.error("a memory growth limit needs at least two stress cycles")
    run = args.output.resolve()
    summary = {"scenes": [], "passed": False}
    names = inputs(cases)
    if args.download:
        # Keep slow network transfers outside the disposable host's idle timer.
        cache_fixtures(args.fixtures, names)
    with portable_krita(args.portable, run, Path(__file__).with_name("probe.py")) as host:
        try:
            summary["fixtures"] = stage_fixtures(args.fixtures, run, names)
            client = Client(host, cold=cases[0] != "flip-close")
            summary["pid"] = host.pid
            for case in cases:
                print(f"Running {case}", flush=True)
                if case == "flip-close":
                    # A separate CLI process can take longer to exit than the timer interval.
                    client.cold = False
                    summary["scenes"].append(flip_close(client))
                elif case == "stress":
                    client.cold = False
                    summary["stress"] = stress(client, args.cycles, args.size)
                    summary["stress"]["private_bytes"]["after_close"] = client.memory()
                    check_growth(summary["stress"], limit)
                else:
                    summary["scenes"].append(scene(client, case))
        except Exception:
            summary["error"] = traceback.format_exc()
            raise
        finally:
            (run / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    summary["passed"] = True
    (run / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    print(f"PASS {run}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
