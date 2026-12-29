import pytest
from pydantic import ValidationError

from krita_relay.contract.registry.catalog import CATALOG, lookup, mounted
from krita_relay.contract.registry.models import (
    AnnotateShapeParams,
    AnnotateTextParams,
    RetouchPixelateParams,
    SkillInstallParams,
)


def test_catalog_contains_only_the_public_commands():
    expected = {
        ("cli", "status"), ("cli", "batch"), ("cli", "doctor"), ("cli", "setup"), ("bridge", "install"), ("skill", "install"),
        ("schema", "list"), ("schema", "inspect"), ("file", "+open"), ("file", "+export"), ("file", "+save-copy"),
        ("undo", "+undo"), ("undo", "+redo"), ("canvas", "+view"),
        ("canvas", "+sample-color"), ("canvas", "+find-color"), ("canvas", "+analyze"),
        ("canvas", "+snapshot"), ("canvas", "+diff"),
        ("layer", "+fill"), ("layer", "+import"), ("adjust", "+monochrome"),
        ("layer", "+remove-background"), ("layer", "+line-art"),
        ("adjust", "+enhance"), ("adjust", "+recolor"), ("adjust", "+replace-color"), ("adjust", "+keep-color"),
        ("annotate", "+spotlight"), ("annotate", "+magnify"),
        ("geometry", "+crop"), ("geometry", "+resize-canvas"), ("geometry", "+scale"), ("geometry", "+orient"),
        ("retouch", "+pixelate"), ("annotate", "+text"), ("annotate", "+shape"),
    }
    assert mounted() == CATALOG
    assert len(CATALOG) == len(expected)
    assert {(entry.domain, entry.command) for entry in mounted()} == expected
    assert len({entry.argv for entry in mounted()}) == len(expected)


def test_command_effects_and_target_restrictions():
    read_only = {("cli", "status"), ("cli", "doctor"), ("schema", "list"), ("schema", "inspect"), ("canvas", "+view"),
                 ("canvas", "+sample-color"), ("canvas", "+find-color"), ("canvas", "+analyze"),
                 ("canvas", "+snapshot"), ("canvas", "+diff")}
    target_forbidden = {
        ("cli", "setup"), ("cli", "doctor"), ("bridge", "install"), ("skill", "install"), ("file", "+open"),
    }
    layer_forbidden = {
        ("cli", "batch"), ("file", "+export"), ("file", "+save-copy"), ("layer", "+fill"), ("layer", "+import"),
        ("undo", "+undo"), ("undo", "+redo"),
        ("geometry", "+crop"), ("geometry", "+resize-canvas"), ("geometry", "+scale"), ("geometry", "+orient"),
        ("annotate", "+text"), ("annotate", "+shape"),
        ("annotate", "+spotlight"), ("annotate", "+magnify"),
    }
    for entry in mounted():
        identity = (entry.domain, entry.command)
        schema = entry.schema()
        assert schema["side_effect"] is (identity not in read_only)
        assert schema["risk"] == ("read" if identity in read_only else "write")
        expected_forbidden = (["doc", "layer"] if identity in target_forbidden
                              else ["layer"] if identity in layer_forbidden else [])
        assert schema["forbidden_options"] == expected_forbidden


def test_command_models_round_trip(tmp_path):
    samples = {
        ("cli", "batch"): {"steps": [{"domain": "canvas", "command": "+analyze"}]},
        ("canvas", "+view"): {"grid": True, "show_selection": True, "backdrop": "checker"},
        ("canvas", "+sample-color"): {"x": 10, "y": 25},
        ("canvas", "+find-color"): {"color": "#998800"},
        ("canvas", "+snapshot"): {},
        ("canvas", "+diff"): {"before": "0" * 32, "allow_rect": {"x": 0, "y": 0, "width": 10, "height": 10},
                              "preserve_alpha": True},
        ("layer", "+fill"): {"color": "#ffffff", "position": "bottom"},
        ("layer", "+import"): {"path": str(tmp_path / "in.png"), "scale": 0.5, "position": "top"},
        ("adjust", "+monochrome"): {"ignore_selection": True},
        ("adjust", "+recolor"): {"source_color": "#FFCC00", "target_color": "#2266FF"},
        ("adjust", "+replace-color"): {"source_color": "#000000", "target_color": "#FFFFFF"},
        ("adjust", "+keep-color"): {"use_selection": True},
        ("adjust", "+enhance"): {"mode": "backlight"},
        ("annotate", "+spotlight"): {"rect": {"x": 5, "y": 5, "width": 20, "height": 12}},
        ("annotate", "+magnify"): {"rect": {"x": 5, "y": 5, "width": 20, "height": 12}},
        ("geometry", "+crop"): {"aspect_ratio": "16:9"},
        ("geometry", "+resize-canvas"): {"width": 800, "height": 600},
        ("geometry", "+scale"): {"width": 400},
        ("geometry", "+orient"): {"flip": "horizontal"},
        ("retouch", "+pixelate"): {"rect": {"x": 0, "y": 0, "width": 8, "height": 8}, "style": "blur"},
        ("annotate", "+text"): {"text": "Label", "x": 10, "y": 20, "stroke_color": "#000000", "stroke_width": 2.0},
        ("annotate", "+shape"): {"kind": "arrow", "from_point": {"x": 0, "y": 0}, "to_point": {"x": 20, "y": 10}},
        ("file", "+open"): {"path": str(tmp_path / "in.png")},
        ("file", "+export"): {"path": str(tmp_path / "out.png"), "overwrite": True},
        ("file", "+save-copy"): {"path": str(tmp_path / "copy.kra")},
        ("undo", "+undo"): {"steps": 2},
        ("undo", "+redo"): {},
        ("schema", "list"): {"full": True},
        ("schema", "inspect"): {"domain": "canvas", "command": "+view"},
        ("skill", "install"): {"target": "claude", "scope": "global"},
    }
    for entry in mounted():
        identity = (entry.domain, entry.command)
        payload = samples.get(identity, {})
        first = entry.model.model_validate(payload)
        dumped = first.model_dump()
        second = entry.model.model_validate(dumped)
        assert second == first, identity
        assert second.model_dump() == dumped, identity
        assert lookup(*identity) is entry


def test_pixelate_and_annotation_variants_round_trip():
    valid_variants = [
        (RetouchPixelateParams, {"rect": {"x": 1, "y": 2, "width": 8, "height": 8}, "block_size": 8}),
        (RetouchPixelateParams, {"rect": {"x": 1, "y": 2, "width": 8, "height": 8}, "style": "blur", "blur_radius": 6.0}),
        (AnnotateTextParams, {"text": "Hi", "x": 10.5, "y": 20.5, "max_width": 200.5, "coord_space": "norm1000"}),
        (AnnotateShapeParams, {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 20, "height": 10}, "corner_radius": 4}),
        (AnnotateShapeParams, {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 20, "height": 10}, "stroke_width": 0, "fill_color": "#00FF00"}),
        (AnnotateShapeParams, {"items": [
            {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}},
            {"kind": "arrow", "from_point": {"x": 0, "y": 0}, "to_point": {"x": 10, "y": 10}},
        ]}),
    ]
    for model_cls, payload in valid_variants:
        first = model_cls.model_validate(payload)
        dumped = first.model_dump()
        second = model_cls.model_validate(dumped)
        assert second == first
        assert second.model_dump() == dumped


def test_invalid_pixels_and_annotation_combinations():
    invalid_cases = [
        (RetouchPixelateParams, {}),
        (RetouchPixelateParams, {"rect": {"x": 0, "y": 0, "width": 5, "height": 5}, "style": "mosaic", "blur_radius": 4.0}),
        (RetouchPixelateParams, {"rect": {"x": 0, "y": 0, "width": 5, "height": 5}, "style": "blur", "block_size": 8}),
        (RetouchPixelateParams, {"rect": {"x": 0.5, "y": 0, "width": 5, "height": 5}}),
        (AnnotateTextParams, {"text": "   ", "x": 0, "y": 0}),
        (AnnotateTextParams, {"text": "Hi", "x": 0.5, "y": 0}),
        (AnnotateTextParams, {"text": "Hi", "x": 0, "y": 0, "stroke_color": "#000000"}),
        (AnnotateTextParams, {"text": "Hi", "x": 0, "y": 0, "stroke_width": 2.0}),
        (AnnotateShapeParams, {}),
        (AnnotateShapeParams, {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "items": [{"kind": "rect", "rect": {"x": 0, "y": 0, "width": 5, "height": 5}}]}),
        (AnnotateShapeParams, {"items": [{"kind": "rect", "rect": {"x": 0, "y": 0, "width": 5, "height": 5}}], "dash": True}),
        (AnnotateShapeParams, {"items": [{"kind": "rect", "rect": {"x": 0, "y": 0, "width": 5, "height": 5}}], "stroke_color": "#FF0000"}),
        (AnnotateShapeParams, {"kind": "arrow", "from_point": {"x": 0, "y": 0}, "to_point": {"x": 10, "y": 10}, "fill_color": "#FF0000"}),
        (AnnotateShapeParams, {"kind": "arrow", "from_point": {"x": 0, "y": 0}, "to_point": {"x": 10, "y": 10}, "corner_radius": 4}),
        (AnnotateShapeParams, {"kind": "arrow", "to_point": {"x": 10, "y": 10}}),
        (AnnotateShapeParams, {"kind": "rect", "from_point": {"x": 1, "y": 2}}),
        (AnnotateShapeParams, {"items": [{"kind": "arrow", "from_point": {"x": 0.5, "y": 0}, "to_point": {"x": 10, "y": 10}}]}),
        (AnnotateShapeParams, {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "head_size": 12}),
        (AnnotateShapeParams, {"items": [{"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "head_size": 16}]}),
        (AnnotateShapeParams, {"kind": "rect", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "stroke_width": 0}),
        (AnnotateShapeParams, {"kind": "arrow", "from_point": {"x": 5, "y": 5}, "to_point": {"x": 5, "y": 5}}),
        (AnnotateShapeParams, {"kind": "rect", "rect": {"x": 0.5, "y": 0, "width": 10, "height": 10}}),
    ]
    for model_cls, payload in invalid_cases:
        with pytest.raises(ValidationError):
            model_cls.model_validate(payload)


def test_skill_install_targets():
    for payload in ({}, {"target": "claude"}, {"dest": "/tmp/skills"}, {"dest": "/tmp/skills", "force": True}):
        first = SkillInstallParams.model_validate(payload)
        dumped = first.model_dump()
        second = SkillInstallParams.model_validate(dumped)
        assert second == first and second.model_dump() == dumped
    for payload in ({"dest": "/tmp/skills", "target": "agents"}, {"dest": "/tmp/skills", "scope": "global"}, {"dest": " "}):
        with pytest.raises(ValidationError):
            SkillInstallParams.model_validate(payload)
