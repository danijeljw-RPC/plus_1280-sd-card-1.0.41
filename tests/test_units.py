import pytest

from avanoa_data import emit, heroes, model


def test_literals():
    assert emit.literal(None) == "NULL"
    assert emit.literal(True) == "TRUE"
    assert emit.literal(3) == "3"
    assert emit.literal(1.5) == "1.5"
    assert emit.literal("O'Hare") == "'O''Hare'"
    assert emit.literal("back\\slash") == "'back\\slash'"
    assert emit.literal(model.Json({"b": 1, "a": "x'y"})) == """'{"a":"x''y","b":1}'"""
    with pytest.raises(ValueError):
        emit.literal(float("nan"))
    with pytest.raises(ValueError):
        emit.literal("nul\x00")


def test_cleaners():
    assert model.text("  ") is None
    assert model.code(" dl ") == "DL"
    assert model.number("2") == 2 and model.number("2.5") == 2.5 and model.number("") is None
    assert model.slug("AW109_Bundesamt für Zivilluftfahrt.png") == "AW109_Bundesamt-fur-Zivilluftfahrt"
    assert model.slug("H60_United States - Army.png") == "H60_United-States-Army"
    assert model.path_key("named:abc") == "named-abc"


@pytest.mark.parametrize("name, expected", [
    ("B747-8F_Lufthansa.png", True),
    ("B767-300ERF_X.png", True),
    ("B737-800_Lufthansa Cargo.png", True),
    ("A321neo_Lufthansa.png", False),
    ("B747-400M_Lufthansa.png", False),
    (None, False),
])
def test_freighter_detection(name, expected):
    assert heroes.is_freighter(name) is expected


def test_compose_keeps_size_and_places_plane_in_the_middle():
    from PIL import Image
    background = Image.new("RGB", (1600, 900), (0, 0, 255))
    livery = Image.new("RGBA", (640, 180), (0, 0, 0, 0))
    livery.paste(Image.new("RGBA", (600, 150), (255, 0, 0, 255)), (20, 15))
    out = heroes.compose(background, livery, "day")
    assert out.size == (1600, 900)
    assert out.getpixel((800, 450))[0] > 200  # plane in the centre
    assert out.getpixel((800, 60)) == (0, 0, 255)  # top band left clear for the app
    assert out.getpixel((800, 860)) == (0, 0, 255)  # bottom band too


def test_add_logo_goes_in_the_top_right_and_leaves_the_rest_alone():
    from PIL import Image
    hero = Image.new("RGB", (1600, 900), (0, 0, 255))
    logo = Image.new("RGBA", (150, 40), (0, 0, 0, 0))
    logo.paste(Image.new("RGBA", (140, 30), (255, 0, 0, 255)), (5, 5))
    out = heroes.add_logo(hero, logo)
    assert out.size == (1600, 900) and out.mode == "RGB"
    margin = round(1600 * heroes.LOGO_MARGIN)
    logo_h = round(900 * heroes.LOGO_MAX_HEIGHT)
    pad = round(logo_h * heroes.LOGO_PADDING)
    centre = (1600 - margin - pad - 10, margin + pad + logo_h // 2)
    assert out.getpixel(centre)[0] > 200 and out.getpixel(centre)[2] < 60  # the logo
    assert out.getpixel((1600 - margin - 3, centre[1]))[1] > 150  # the light plate around it
    assert out.getpixel((40, 40)) == (0, 0, 255)  # top left untouched
    assert out.getpixel((800, 450)) == (0, 0, 255)  # middle untouched
    assert out.getpixel((1600 - margin // 2, margin + 5)) == (0, 0, 255)  # margin kept clear
