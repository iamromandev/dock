"""The names of a clip set."""

from files.output import reserve_set


def test_reserve_set_moves_the_whole_set_to_the_first_base_with_every_name_free(tmp_path):
    # Bug caught: a set that mixes bases (clip-1 of `talk`, clip-2 of `talk-2`) or reuses a name that is taken.
    assert reserve_set(str(tmp_path), "talk", 2) == "talk"
    (tmp_path / "talk-clip-2.mp4").write_text("x")
    assert reserve_set(str(tmp_path), "talk", 2) == "talk-2"
    (tmp_path / "talk-2-clips.md").write_text("x")
    assert reserve_set(str(tmp_path), "talk", 2) == "talk-3"
    assert reserve_set(str(tmp_path), "talk", 1) == "talk"
