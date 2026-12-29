"""Exercise the QA driver's session and evidence checks without running Krita."""
from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from scripts.krita_live import __main__ as driver
from scripts.krita_live.client import Client


@pytest.fixture
def host(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    env = dict(LOGNAME="qa-test", KRITA_RELAY_CONFIG_DIR=str(config), KRITA_RELAY_CACHE_DIR=str(tmp_path / "cache"))
    (config / "bridge.json").write_text(json.dumps(dict(pid=123, address=r"\\.\pipe\krita-relay-qa-test")))
    (tmp_path / "reply-0.json").write_text(json.dumps(dict(pid=123, seq=0, ready=True)))
    return SimpleNamespace(pid=123, run=tmp_path, env=env, process=SimpleNamespace(poll=lambda: None))


@pytest.mark.parametrize("file,change,message", [
    ("reply-0.json", dict(pid=456), "Wrong session or message"),
    ("reply-0.json", dict(seq=1), "Wrong session or message"),
    ("config/bridge.json", dict(pid=456), "Wrong Krita session"),
    ("config/bridge.json", dict(address="krita-relay-other"), "Wrong Krita session"),
    ("config/bridge.json", dict(address=r"\\other\pipe\krita-relay-qa-test"), "Wrong Krita session"),
    ("config/bridge.json", dict(address="not-krita-relay-qa-test"), "Wrong Krita session"),
])
def test_rejects_wrong_host_before_recording(host, file, change, message):
    path = host.run / file
    path.write_text(json.dumps(json.loads(path.read_bytes()) | change))
    with pytest.raises(RuntimeError, match=message):
        Client(host)
    assert not (host.run / "measurements.jsonl").exists()


def test_rechecks_discovery_before_each_request(host):
    client = Client(host)
    (host.run / "config/bridge.json").write_text(json.dumps(dict(pid=123, address="krita-relay-other")))
    (host.run / "reply-1.json").write_text(json.dumps(dict(pid=123, seq=1)))
    with pytest.raises(RuntimeError, match="Wrong Krita session"):
        client.inspect()
    assert not (host.run / "request-1.json").exists()


@pytest.mark.parametrize("cases,expected", [
    (("smoke", "complex", "soft", "flip-close", "edit-close"), set()),
    (("layers",), {"anime"}),
    (("large",), {"anime"}),
    (("stress",), {"anime"}),
    (("portrait", "photo"), {"portrait", "photo"}),
    ((*driver.SCENES, "stress"), {"anime", "portrait", "photo", "impasto"}),
])
def test_only_required_fixture_images_are_staged(cases, expected):
    assert driver.inputs(cases) == expected


class SmokeClient:
    def __init__(self, run, fault):
        self.run, self.fault = run, fault
        self.records = []
        self.closed = 0

    def new(self, case, size):
        assert (case, size) == ("smoke", 256)
        self.image = np.full((size, size, 4), (0, 255, 0, 255), dtype=np.uint8)
        self.start = dict(size=size, depth="U8", source="src", source_sha="red", active="src", layers=1,
                          groups=0, filters=0, masks=0, selection_sha=None, patch_sha=None, composite_sha="red")
        self.after = dict(self.start, active="patch", layers=2, patch_sha="green", composite_sha=sha256(self.image).hexdigest())
        return self.start.copy()

    def inspect(self):
        return self.current.copy()

    def call(self, domain, command, *args):
        if domain == "adjust":
            assert command == "+replace-color" and args[args.index("--name") + 1] == "QA result"
            self.current = self.after
            return dict(source_layer="src", uuid="patch", changed_pixels=256**2, undo_steps=1), 4
        if domain == "file":
            assert (command, *args) == ("+export", "--path", str(self.run / "smoke-result.png"))
            if self.fault == "export":
                self.image[0, 0, 0] = 1
            Path(args[1]).write_bytes(cv2.imencode(".png", self.image)[1].tobytes())
            return dict(path=args[1]), 3
        assert domain == "undo" and args == ("--steps", "1")
        self.current = {"+undo": self.start, "+redo": self.after}[command].copy()
        if self.fault == command:
            self.current["source_sha" if command == "+undo" else "patch_sha"] = "drift"
        return dict(performed=0 if self.fault == "partial" else 1), 2

    def memory(self):
        return 1000

    def record(self, row):
        self.records.append(row)

    def close(self):
        self.closed += 1


@pytest.mark.parametrize("fault,message", [
    (None, None),
    ("export", "export pixels"),
    ("partial", "Incomplete history operation"),
    ("+undo", "changed source_sha"),
    ("+redo", "changed patch_sha"),
])
def test_driver_reports_only_verified_scenes_and_closes_documents(host, monkeypatch, fault, message):
    client = SmokeClient(host.run, fault)
    monkeypatch.setattr(driver, "portable_krita", lambda *args: nullcontext(host))
    monkeypatch.setattr(driver, "stage_fixtures", lambda *args, **kwargs: {})
    monkeypatch.setattr(driver, "Client", lambda host, cold: client)
    with pytest.raises(RuntimeError, match=message) if message else nullcontext():
        driver.main(["--portable", "unused", "--output", str(host.run), "--only", "smoke"])
    summary = json.loads((host.run / "summary.json").read_bytes())
    assert client.closed == 1
    assert summary["scenes"] == client.records
    if message:
        assert summary["passed"] is False and not client.records and message in summary["error"]
    else:
        assert summary["passed"] is True
        result, = client.records
        assert result["history_ms"] == {"+undo": 2, "+redo": 2}
        assert result["export_ms"] == 3 and result["changed"] == 256**2


@pytest.mark.parametrize("crash", [False, True])
def test_flip_close_driver_requires_a_live_host_after_every_flip(host, monkeypatch, crash):
    calls, records = [], []

    def new(case, size):
        assert size == 256
        calls.append(case)
        return {"selection_sha": "weights" if case == "soft" else None}

    def flip(*args):
        assert not client.cold and args[:3] == ("geometry", "+orient", "--flip")
        steps = 3 if calls[-1] == "soft" else 1
        calls.append(args[3])
        return {"undo_steps": steps}, 10

    def close():
        calls.append("close")
        if crash:
            raise RuntimeError("Krita exited before responding")

    client = SimpleNamespace(new=new, call=flip, close=close, record=records.append)
    monkeypatch.setattr(driver, "portable_krita", lambda *args: nullcontext(host))
    monkeypatch.setattr(driver, "Client", lambda host, cold: client)
    with pytest.raises(RuntimeError, match="Krita exited") if crash else nullcontext():
        driver.main(["--portable", "unused", "--output", str(host.run), "--only", "flip-close"])
    summary = json.loads((host.run / "summary.json").read_bytes())
    assert summary["passed"] is (not crash) and summary["scenes"] == records
    if crash:
        assert calls == ["soft", "horizontal", "close"] and not records
    else:
        assert calls == [step for case in ("soft", "smoke") for axis in ("horizontal", "vertical")
                         for step in (case, axis, "close")]
        assert len(records[0]["checks"]) == 4


@pytest.mark.parametrize("fault,message", [
    (None, None),
    ("size", "Unexpected scale dimensions"),
    ("steps", "Unexpected flip history"),
    ("undo", "Incomplete undo after flip"),
    ("setup", "Incomplete undo before redo"),
    ("redo", "Incomplete redo after flip"),
    ("crash", "Krita exited"),
])
def test_edit_close_checks_edits_and_history_before_recording(host, monkeypatch, fault, message):
    documents, records = [], []

    def new(case, size):
        assert size == 256
        documents.append([case])
        return {"selection_sha": "weights" if case == "soft" else None}

    def call(domain, command, *args):
        assert not client.cold
        actions = documents[-1]
        if domain == "geometry":
            if command == "+orient":
                assert args in (("--degrees", "90"), ("--flip", "horizontal"))
                edit = "rotate" if args[0] == "--degrees" else "flip"
                width, height = (135, 120) if edit == "rotate" else (256, 256)
            else:
                edit = command[1:]
                width, height = int(args[args.index("--width") + 1]), int(args[args.index("--height") + 1])
            actions.append(edit)
            steps = 3 if edit == "flip" and actions[0] == "soft" and fault != "steps" else 1
            return dict(undo_steps=steps, width=width, height=0 if fault == "size" and edit == "scale" else height), 1
        steps = 3 if actions[:2] == ["soft", "flip"] else 1
        assert domain == "undo" and args == ("--steps", str(steps))
        actions.append(command[1:])
        if steps == 3 and (fault == command[1:] or fault == "setup" and len(documents) == 7):
            steps -= 1
        return dict(performed=steps), 2

    def close():
        documents[-1].append("close")
        if fault == "crash" and len(documents) == 14:
            raise RuntimeError("Krita exited before responding")

    client = SimpleNamespace(new=new, call=call, close=close, record=records.append)
    monkeypatch.setattr(driver, "portable_krita", lambda *args: nullcontext(host))
    monkeypatch.setattr(driver, "Client", lambda host, cold: client)
    with pytest.raises(RuntimeError, match=message) if fault else nullcontext():
        driver.main(["--portable", "unused", "--output", str(host.run), "--only", "edit-close"])
    summary = json.loads((host.run / "summary.json").read_bytes())
    assert summary["passed"] is (not fault) and summary["scenes"] == records
    assert all(actions[-1] == "close" for actions in documents)
    if fault:
        assert not records
    else:
        expected = [("crop",), ("crop", "rotate"), ("scale",), ("crop", "undo"), ("crop", "undo", "redo"),
                    ("flip", "undo"), ("flip", "undo", "redo")]
        assert documents == [[case, *actions, "close"] for case in ("soft", "smoke") for actions in expected]
        assert len(records[0]["checks"]) == 14


@pytest.mark.parametrize("limit", [None, 1.25, 2.0])
def test_stress_growth_limit_includes_equality(limit):
    report = {"private_bytes": {"slope_per_cycle": 1.25 * 1024**2}}
    driver.check_growth(report, limit)
    assert report["growth_mib_per_cycle"] == 1.25


def test_memory_regression_is_reported_even_if_pixel_checks_pass():
    report = {"private_bytes": {"slope_per_cycle": 80 * 1024**2}}
    with pytest.raises(RuntimeError, match="private memory"):
        driver.check_growth(report, 5.0)
    assert report["limit_mib_per_cycle"] == 5.0
    assert report["growth_mib_per_cycle"] == 80


@pytest.mark.parametrize("value,args", [("-1", []), ("nan", []), ("inf", []), ("0", ["--cycles", "1"]),
                                       ("0", ["--only", "smoke"])])
def test_growth_limit_rejects_invalid_configuration_before_launch(value, args):
    with pytest.raises(SystemExit) as error:
        driver.main(["--portable", "unused", "--output", "unused", "--suite", "stress",
                     "--max-growth-mib-per-cycle", value, *args])
    assert error.value.code == 2


@pytest.mark.parametrize("cause", [
    dict(phase="file_export"), dict(outcome="unknown"), dict(business_sent=True),
])
def test_complex_scene_requires_the_expected_export_refusal(tmp_path, cause):
    failure = dict(phase="check_composite", outcome="not_applied", business_sent=False) | cause
    result = dict(composite_risks=["filter"], composite_check_required=True)
    details = dict(failed_step=2, completed=1, failed_effect=failure, results=[result])
    reply = dict(ok=False, error=dict(details=details))
    client = SimpleNamespace(run=tmp_path, invoke=lambda *args: (reply, 5))
    with pytest.raises(RuntimeError, match="Unexpected export failure"):
        driver.edited_scene(client, "complex", 4096, {})


def test_download_failure_happens_before_host_start(monkeypatch, tmp_path):
    def offline(directory, names):
        assert directory == tmp_path and names == {"anime"}
        raise FileNotFoundError("No fixture")

    monkeypatch.setattr(driver, "cache_fixtures", offline)
    monkeypatch.setattr(driver, "portable_krita", lambda *args: pytest.fail("Started before download"))
    with pytest.raises(FileNotFoundError, match="No fixture"):
        driver.main(["--portable", "unused", "--output", "unused", "--only", "layers", "--download",
                     "--fixtures", str(tmp_path)])


@pytest.mark.parametrize("fault", [None, "order", "pixel", "layer", "incomplete"])
def test_layer_batch_verifies_each_source_sample(fault):
    points = [dict(x=i, y=20, rgba=[i, 255, 2, 128]) for i in range(16)]

    def call(*args):
        assert args[:2] == ("batch", "--steps")
        steps = json.loads(args[-1])
        assert len(steps) == 16
        rows = []
        for i, step in enumerate(steps):
            assert step == dict(domain="canvas", command="+sample-color", layer="layer", params=dict(x=i, y=20))
            rows.append(dict(document_id="doc", layer="layer", color=f"#{i:02X}FF02", rgba=[i, 255, 2, 128],
                             region=dict(x=i, y=20, width=1, height=1)))
        if fault == "pixel":
            rows[-1]["rgba"][-1] = 255
        if fault == "order":
            rows.reverse()
        if fault == "layer":
            rows[0]["layer"] = "other"
        return dict(completed=15 if fault == "incomplete" else 16, undo_steps=0, results=rows), 123

    client = SimpleNamespace(doc_id="doc", call=call)
    with pytest.raises(RuntimeError) if fault else nullcontext():
        assert driver.sample_layers(client, dict(source="layer", samples=points)) == 123
