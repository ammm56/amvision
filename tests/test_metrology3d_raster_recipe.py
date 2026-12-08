"""栅格验收配方必须接受浏览器实际类型，不能靠伪造二进制 MIME 通过。"""

import pytest

from tests.integration.metrology3d.test_raster_published import raster_documents
from tests.integration.metrology3d.test_thickness_published import thickness_documents
from tests.test_metrology3d_raster_conversion import specification


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("npy", ["application/octet-stream"]),
        ("png", ["image/png", "application/octet-stream"]),
        ("tiff", ["image/tiff", "application/octet-stream"]),
    ],
)
def test_file_contract_matches_real_browser_mime(kind, expected):
    template, app = raster_documents(spec=specification(), file_format=kind)
    binding = next(b for b in app.bindings if b.direction == "input")
    assert binding.config["allowed_media_types"] == expected
    assert binding.config["max_file_bytes"] == 1_000_000_000
    assert template.nodes[0].parameters["settings"]["file_format"] == kind


def test_thickness_recipe_reuses_tiff_contract_without_loosening_it():
    _, app, _ = thickness_documents(complete=True)
    binding = next(b for b in app.bindings if b.direction == "input")
    assert binding.config["allowed_media_types"] == [
        "image/tiff",
        "application/octet-stream",
    ]
    assert "image/*" not in binding.config["allowed_media_types"]
