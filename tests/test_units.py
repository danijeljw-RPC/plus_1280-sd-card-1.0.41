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
