"""Pasted Unicode spaces are query separators; controls remain invalid."""
import pytest

from local_crawler.primary_filters import validate_primary_search


@pytest.mark.parametrize("space", ["\u3000", "\u00a0"])
def test_unicode_space_separators_preserve_korean_query_words(space):
    result = validate_primary_search(f"조선{space}역사", language=f"{space}ko{space}",
                                     material_type=f"sound{space}recording")
    assert result["query"] == "조선 역사"
    assert result["language"] == "korean" and result["material_type"] == "audio"


@pytest.mark.parametrize("control", ["\u0085", "\u200b"])
def test_controls_and_format_characters_remain_rejected(control):
    with pytest.raises(ValueError):
        validate_primary_search(f"조선{control}역사")
