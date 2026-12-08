"""Reading the --bg colour."""

import pytest

from image import color


@pytest.mark.parametrize("text,rgb", [("#f00", (255, 0, 0)), ("#1A2b3C", (26, 43, 60)), ("white", (255, 255, 255)),
                                      ("Navy", (0, 0, 128))])
def test_hex_and_css_names_parse(text, rgb):
    assert color.parse(text) == rgb


@pytest.mark.parametrize("text", ["#f008", "#ff000080", "rgb(1,2,3)", "rgba(1,2,3,0.5)", "hsl(0,100%,50%)", "#ggg", "",
                                  "notacolour", "bg.jpg", "#ff00"])
def test_alpha_forms_and_other_text_are_refused(text):
    with pytest.raises(ValueError):
        color.parse(text)
