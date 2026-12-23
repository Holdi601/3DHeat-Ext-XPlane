"""Converted flights go to the 3DHeat library's own folder for the game, once (never `xplane/xplane`)."""

from heat3d_ext_xplane import config
from heat3d_ext_xplane.convert import Converter


def test_flights_go_to_the_librarys_folder_for_their_game(tmp_path, monkeypatch):
    monkeypatch.setenv("HEAT3D_LEVELS", str(tmp_path / "levels"))
    out = config.default_out()
    assert out == tmp_path / "converted" / "xplane"
    assert Converter(tmp_path / "a.h3x", out).game_out == out
    assert Converter(tmp_path / "a.h3x", tmp_path / "elsewhere").game_out == tmp_path / "elsewhere" / "xplane"
