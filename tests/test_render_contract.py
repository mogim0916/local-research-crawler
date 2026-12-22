import pytest

from local_crawler.render_contract import RenderOptions


@pytest.mark.parametrize("options", [
    {"wait_ms": -1}, {"wait_ms": 30_001}, {"wait_ms": True}, {"wait_for_selector": " "},
    {"wait_for_selector": "a" * 501}, {"screenshot": "page"}, {"scroll": 1}, {"mobile": None}])
def test_render_options_reject_invalid_values(options):
    with pytest.raises(ValueError):
        RenderOptions(**options)


def test_render_options_defaults_are_valid():
    options = RenderOptions(wait_for_selector="#content", wait_ms=500, screenshot="full")
    assert options.scroll and options.include_frames and not options.mobile
