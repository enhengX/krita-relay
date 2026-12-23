import pytest
from pydantic import ValidationError

from krita_relay.contract.registry.catalog import lookup


@pytest.mark.parametrize("values", [
    {"color": "#123456", "name": "  "},
    {"color": "#123456", "above": " "},
    {"color": "#123456", "position": "top", "below": "Base"},
    {"color": "invalid"},
])
def test_layer_fill_rejects_blank_targets_and_invalid_color(values):
    model = lookup("layer", "+fill").model
    with pytest.raises(ValidationError):
        model.model_validate(values)


def test_layer_fill_defaults_use_selection_false_and_round_trips():
    model = lookup("layer", "+fill").model
    defaulted = model.model_validate({"color": "#12345678"}).model_dump()
    assert defaulted["use_selection"] is False
    assert model.model_validate(defaulted).model_dump() == defaulted
    explicit = model.model_validate({"color": "#12345678", "use_selection": True, "position": "bottom"}).model_dump()
    assert explicit["use_selection"] is True
    assert model.model_validate(explicit).model_dump() == explicit


@pytest.mark.parametrize("options", [
    {"path": "relative.png"},
    {"x": 0.5},
    {"scale": 0},
    {"name": "   "},
    {"above": "Text", "below": "Background"},
])
def test_layer_import_rejects_invalid_path_or_placement(options, tmp_path):
    with pytest.raises(ValidationError):
        lookup("layer", "+import").model.model_validate({"path": str(tmp_path / "icon.png"), **options})


@pytest.mark.parametrize("command", ["+open", "+export"])
def test_file_commands_reject_relative_paths(command):
    model = lookup("file", command).model
    with pytest.raises(ValidationError):
        model.model_validate({"path": "relative/image.png"})


def test_file_export_overwrite_defaults_false(tmp_path):
    model = lookup("file", "+export").model
    dumped = model.model_validate({"path": str(tmp_path / "out.png")}).model_dump()
    assert dumped["overwrite"] is False
    assert model.model_validate(dumped).model_dump() == dumped


@pytest.mark.parametrize("suffix", [".png", ".jpg", ".jpeg", ".JPG", ".PNG"])
def test_export_accepts_png_and_jpeg(suffix, tmp_path):
    path = str(tmp_path / ("output" + suffix))
    assert lookup("file", "+export").model(path=path).path == path


@pytest.mark.parametrize("path", ["out", "out.png.txt", "out.gif"])
def test_export_requires_a_supported_extension(path, tmp_path):
    with pytest.raises(ValidationError):
        lookup("file", "+export").model(path=str(tmp_path / path))
