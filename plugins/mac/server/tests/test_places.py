"""The category table: the only folders the helper may ever remove."""

import places


def test_the_table_is_the_one_in_the_spec():
    assert {(p.category, p.path, p.preselected) for p in places.PLACES} == {
        ("dev", ".cache/uv", True),
        ("dev", ".cargo/registry", True),
        ("dev", "go/pkg/mod", True),
        ("dev", ".gradle/caches", True),
        ("dev", ".konan", True),
        ("dev", ".npm/_cacache", True),
        ("dev", ".m2/repository", False),  # may hold packages that cannot be downloaded again
        ("brew", "Library/Caches/Homebrew", True),
        ("xcode", "Library/Developer/Xcode/DerivedData", True),
        ("xcode", "Library/Developer/CoreSimulator/Caches", True),
    }
    for p in places.PLACES:
        assert set(p.apps) == ({"com.apple.dt.Xcode", "com.apple.iphonesimulator"} if p.category == "xcode" else set())
