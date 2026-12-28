import json
from pathlib import Path

import pytest

from krita_relay import app, kernel
from krita_relay.contract.registry.catalog import lookup, mounted
from krita_relay.contract.wire import protocol

pytestmark = pytest.mark.usefixtures("runtime_env")


def call(capsys, args):
    code = app.main(args)
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("args", [
    ["canvas", "+view", "--max-size", value] for value in ["0", "-1", "63", "8193", "1.5", "true"]
] + [
    ["canvas", "+view", "--region", value] for value in ["{}", '{"x":0,"y":0,"width":0,"height":1}', '{"x":true,"y":0,"width":1,"height":1}', "[]"]
] + [
    ["canvas", "+view", "--region", '{"x":1.5,"y":0,"width":10,"height":10}'],
    ["canvas", "+sample-color", "--x", "0.5", "--y", "0"],
    ["canvas", "+find-color", "--color", "#ffcc88", "--tolerance", "256"],
    ["canvas", "+find-color", "--color", "#ffcc8800"],
    ["canvas", "+analyze", "--limit", "0"],
    ["canvas", "+analyze", "--doc", ""],
    ["canvas", "+analyze", "--layer", "  "],
    ["adjust", "+replace-color", "--source-color", "#000000", "--target-color", "#888888",
     "--rect", '{"x":0,"y":0,"width":2,"height":2}', "--use-selection"],
    ["batch", "--steps", "[]"],
    ["batch", "--steps", '[{"domain":"cli","command":"batch"}]'],
    ["batch", "--steps", '[{"domain":"file","command":"+open","params":{"path":"/tmp/in.png"}}]', "--doc", "d"],
    ["batch", "--steps", '[{"domain":"canvas","command":"+view"}]', "--layer", "Photo"],
    ["canvas", "+view", "--coord-region", '{"x":0,"y":0,"width":100,"height":100}'],
    ["canvas", "+view", "--region", '{"x":0,"y":0,"width":10,"height":10}', "--regions", '[{"x":0,"y":0,"width":10,"height":10},{"x":10,"y":0,"width":10,"height":10}]'],
    ["canvas", "+view", "--regions", '[{"x":0,"y":0,"width":10,"height":10}]'],
    ["canvas", "+view", "--regions", '[{"x":0,"y":0,"width":10,"height":10},{"x":1,"y":0,"width":10,"height":10},{"x":2,"y":0,"width":10,"height":10},{"x":3,"y":0,"width":10,"height":10},{"x":4,"y":0,"width":10,"height":10},{"x":5,"y":0,"width":10,"height":10},{"x":6,"y":0,"width":10,"height":10}]'],
    ["canvas", "+view", "--regions", '[{"x":0,"y":0,"width":10,"height":10,"label":" "},{"x":10,"y":0,"width":10,"height":10}]'],
    ["canvas", "+view", "--regions", '[{"x":0.5,"y":0,"width":10,"height":10},{"x":10,"y":0,"width":10,"height":10}]'],
    ["geometry", "+crop"],
    ["geometry", "+crop", "--x", "-1", "--y", "0", "--width", "1", "--height", "1"],
    ["geometry", "+crop", "--x", "1.5", "--y", "0", "--width", "10", "--height", "10"],
    ["geometry", "+crop", "--x", "0", "--y", "0", "--width", "0", "--height", "1"],
    ["geometry", "+crop", "--x", "0", "--y", "0", "--width", "100001", "--height", "1"],
    ["undo", "+undo", "--steps", "0"], ["undo", "+redo", "--steps", "51"],
    ["undo", "+undo", "--steps", "1.5"],
    ["undo", "+undo", "--layer", "Photo"],
    ["undo", "+redo", "--layer", "Photo"],
    ["adjust", "+monochrome", "--name", "  "],
    ["adjust", "+enhance", "--mode", "missing"],
    ["adjust", "+enhance", "--strength", "1.5"],
    ["adjust", "+recolor", "--source-color", "#FFFF00"],
    ["adjust", "+recolor", "--source-color", "#FFFF00FF", "--target-color", "#00FF00"],
    ["adjust", "+keep-color"],
    ["adjust", "+keep-color", "--use-selection", "--rect", '{"x":0,"y":0,"width":5,"height":2}'],
    ["adjust", "+keep-color", "--source-color", "#FF0000", "--tolerance", "181"],
    ["layer", "+remove-background", "--tolerance", "-1"],
    ["layer", "+line-art", "--paper", "0"],
    ["geometry", "+scale", "--width", "120", "--layer", "Photo"],
    ["file", "+open", "--path", "/tmp/in.png", "--doc", "doc-123"],
    ["file", "+export", "--path", "/tmp/out.txt"],
    ["annotate", "+shape", "--kind", "unknown"],
    ["schema", "canvas", "+view", "--full"],
])
@pytest.mark.parametrize("dry_run", [False, True])
def test_invalid_params_never_dispatch(capsys, args, dry_run):
    code, envelope = call(capsys, args + (["--dry-run"] if dry_run else []))
    assert code == 1
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize("args,expected", [
    (["canvas", "+view"], {
        "max_size": 1024, "region": None, "regions": None, "coord_space": "doc", "coord_region": None,
        "grid": False, "show_selection": False, "backdrop": "transparent",
    }),
    (["canvas", "+view", "--max-size", "64", "--grid", "--show-selection", "--backdrop", "checker"], {
        "max_size": 64, "region": None, "regions": None, "coord_space": "doc", "coord_region": None,
        "grid": True, "show_selection": True, "backdrop": "checker",
    }),
    (["canvas", "+view", "--max-size", "8192"], {
        "max_size": 8192, "region": None, "regions": None, "coord_space": "doc", "coord_region": None,
        "grid": False, "show_selection": False, "backdrop": "transparent",
    }),
    (["canvas", "+view", "--coord-space", "norm1000", "--coord-region", '{"x":100,"y":200,"width":400,"height":300}', "--regions", '[{"x":0,"y":0,"width":500,"height":500,"label":"A"},{"x":500,"y":500,"width":500,"height":500}]'], {
        "max_size": 1024, "region": None,
        "regions": [
            {"x": 0.0, "y": 0.0, "width": 500.0, "height": 500.0, "label": "A"},
            {"x": 500.0, "y": 500.0, "width": 500.0, "height": 500.0, "label": None},
        ],
        "coord_space": "norm1000", "coord_region": {"x": 100, "y": 200, "width": 400, "height": 300},
        "grid": False, "show_selection": False, "backdrop": "transparent",
    }),
    (["adjust", "+monochrome"], {"name": "Monochrome", "ignore_selection": False}),
    (["adjust", "+monochrome", "--ignore-selection", "--name", "BW"], {"name": "BW", "ignore_selection": True}),
    (["undo", "+undo"], {"steps": 1}),
    (["undo", "+redo", "--steps", "50"], {"steps": 50}),
    (["geometry", "+crop", "--x", "0", "--y", "100000", "--width", "1", "--height", "100000"], {
        "x": 0.0, "y": 100000.0, "width": 1.0, "height": 100000.0,
        "aspect_ratio": None, "anchor": None, "coord_space": "doc", "coord_region": None,
    }),
])
def test_valid_params_defaults_and_boundaries(capsys, args, expected):
    code, envelope = call(capsys, args + ["--dry-run"])
    assert code == 0
    assert envelope["result"]["request"]["params"] == expected


def test_schema_matches_actual_defaults_and_bounds(capsys):
    code, output = call(capsys, ["schema", "canvas", "+view"])
    properties = output["result"]["params"]["properties"]
    assert code == 0
    assert properties["max_size"]["type"] == "integer"
    assert properties["max_size"]["default"] == 1024
    assert properties["max_size"]["minimum"] == 64
    assert properties["max_size"]["maximum"] == 8192
    _, output = call(capsys, ["schema", "adjust", "+monochrome"])
    properties = output["result"]["params"]["properties"]
    assert set(properties) == {"name", "ignore_selection"}
    assert properties["ignore_selection"]["default"] is False
    _, output = call(capsys, ["schema", "retouch", "+pixelate"])
    assert output["result"]["params"]["required"] == ["rect"]
    _, output = call(capsys, ["schema", "annotate", "+shape"])
    assert output["result"]["params"]["$defs"]["ShapeItem"]["properties"]["kind"]["enum"] == ["rect", "arrow"]


def test_configured_view_default_in_schema_and_dry_run(capsys):
    (protocol.config_dir() / "config.toml").write_text("[canvas]\nview_max_size = 512\n")
    _, output = call(capsys, ["schema", "canvas", "+view"])
    assert output["result"]["params"]["properties"]["max_size"]["default"] == 512
    _, output = call(capsys, ["canvas", "+view", "--dry-run"])
    assert output["result"]["request"]["params"]["max_size"] == 512
    _, output = call(capsys, ["batch", "--steps", '[{"domain":"canvas","command":"+view"}]', "--dry-run"])
    assert output["result"]["request"]["params"]["steps"][0]["params"]["max_size"] == 512


def test_schema_list_compact_by_default_and_full_on_flag(capsys):
    code, compact = call(capsys, ["schema"])
    assert code == 0 and len(compact["result"]["commands"]) == len(mounted())
    assert "params" not in compact["result"]["commands"][0]
    assert compact["result"]["hint"]
    code, full = call(capsys, ["schema", "--full"])
    assert code == 0 and len(full["result"]["commands"]) == len(mounted())
    assert "params" in full["result"]["commands"][0]
    assert len(json.dumps(compact)) < len(json.dumps(full)) // 3


def test_view_regions_kernel_resolves_norm1000_in_single_render_call():
    calls = []
    doc_id = "doc-" + "9" * 32 + "-9"

    class SheetPeer:
        def call(self, op, params):
            calls.append((op, params))
            if op == "doc.info":
                return {"document_id": doc_id, "width": 1000, "height": 2000}
            Path(params["out_path"]).write_bytes(b"png")
            return {
                "document_id": doc_id, "image_width": 640, "image_height": 360,
                "has_grid": True, "selection_shown": False, "backdrop": "transparent", "layer": None,
                "panels": [
                    {"label": "Full", "region": {"x": 0, "y": 0, "width": 1000, "height": 2000},
                     "image_rect": {"x": 12, "y": 36, "width": 300, "height": 300}, "scale": 0.3, "scale_x": 0.3, "scale_y": 0.15},
                    {"label": "#2", "region": {"x": 200, "y": 400, "width": 500, "height": 600},
                     "image_rect": {"x": 324, "y": 36, "width": 300, "height": 300}, "scale": 0.6, "scale_x": 0.6, "scale_y": 0.5},
                ],
            }

    validated = lookup("canvas", "+view").model.model_validate({
        "coord_space": "norm1000", "grid": True,
        "regions": [
            {"x": 0, "y": 0, "width": 1000, "height": 1000, "label": "Full"},
            {"x": 200, "y": 200, "width": 500, "height": 300},
        ],
    }).model_dump()
    result = kernel.execute("canvas", "+view", validated, request_id="r1",
                            deadline_mono=protocol.monotonic() + 5, config=app.load_config(),
                            options={"doc": doc_id, "layer": None}, client=SheetPeer())
    assert [op for op, _ in calls] == ["doc.info", "doc.render"]
    assert calls[1][1]["regions"] == [
        {"x": 0, "y": 0, "width": 1000, "height": 2000, "label": "Full"},
        {"x": 200, "y": 400, "width": 500, "height": 600},
    ]
    assert "region" not in calls[1][1]
    assert len(result["panels"]) == 2 and result["panels"][0]["label"] == "Full"
    assert result["width"] == 640 and result["height"] == 360


def test_view_regions_rejects_stale_bridge_missing_panels_before_cache_write():
    doc_id = "doc-" + "9" * 32 + "-9"

    class StalePeer:
        def call(self, op, params):
            if op == "doc.info":
                return {"document_id": doc_id, "width": 100, "height": 100}
            Path(params["out_path"]).write_bytes(b"png")
            return {"document_id": doc_id, "image_width": 100, "image_height": 100}

    validated = lookup("canvas", "+view").model.model_validate({
        "regions": [
            {"x": 0, "y": 0, "width": 50, "height": 50},
            {"x": 50, "y": 50, "width": 50, "height": 50},
        ],
    }).model_dump()
    with pytest.raises(protocol.OpError) as caught:
        kernel.execute("canvas", "+view", validated, request_id="r2",
                       deadline_mono=protocol.monotonic() + 5, config=app.load_config(),
                       options={"doc": doc_id, "layer": None}, client=StalePeer())
    assert caught.value.code == protocol.PROTOCOL_MISMATCH
    assert not list((protocol.cache_dir() / "views").iterdir())


@pytest.mark.parametrize("dry_run", [False, True])
def test_retouch_layer_conflicts_are_local(capsys, dry_run):
    argv = ["retouch", "+pixelate", "--rect", '{"x":0,"y":0,"width":8,"height":8}', "--sample-merged", "--layer", "A"]
    code, response = call(capsys, argv + (["--dry-run"] if dry_run else []))
    assert code == 1
    assert response["error"]["code"] == "INVALID_PARAMS"


@pytest.mark.parametrize("args", [
    ["--no-sample-merged", "--layer", "A"],
    ["--sample-merged"],
])
def test_retouch_compatible_options_can_be_previewed(capsys, args):
    argv = ["retouch", "+pixelate", "--rect", '{"x":0,"y":0,"width":8,"height":8}', *args, "--dry-run"]
    code, response = call(capsys, argv)
    assert code == 0 and response["ok"]


@pytest.mark.parametrize("command", ["+recolor", "+replace-color"])
def test_local_recolor_help(capsys, command):
    code, output = call(capsys, ["schema", "adjust", command])
    fields = output["result"]["params"]["properties"]
    assert code == 0 and "changed_pixels" in fields["name"]["description"]
    assert fields["use_selection"]["default"] is False
    assert not {"crop_to_selection", "hide_mask", "source_guard"} & set(fields)
