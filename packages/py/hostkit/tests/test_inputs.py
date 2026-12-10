"""Typed command inputs: unit tests (declarations, parsing) and e2e. Run `make test`."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit.inputs import InputSpec, UsageError, check_values, parse_args, specs_from_toml

FETCH = [
    {"name": "url", "type": "string", "required": True},
    {"name": "output", "type": "string", "flag": "--output", "short": "-o"},
    {"name": "retries", "type": "int", "flag": "--retries", "default": 3},
    {"name": "quiet", "type": "bool", "flag": "--quiet"},
]


MERGE = [
    {"name": "action", "type": "string", "required": True},
    {"name": "files", "type": "list", "required": True},
    {"name": "out", "type": "string", "flag": "--out", "short": "-o"},
]


class CheckValuesTests(unittest.TestCase):
    SPECS = specs_from_toml("fetch", FETCH)

    def fails(self, values, text):
        with self.assertRaises(UsageError) as cm:
            check_values(self.SPECS, values)
        self.assertIn(text, str(cm.exception))

    def test_wrong_types_are_rejected(self):
        self.fails({"url": "u", "retries": "x"}, "must be an integer")
        self.fails({"url": "u", "retries": True}, "must be an integer")
        self.fails({"url": 3}, "must be a string")
        self.fails({"url": "u", "quiet": "yes"}, "must be a boolean")

    def test_list_values_must_be_lists_of_strings(self):
        specs = specs_from_toml("merge", MERGE)
        for bad in ("a.pdf", ["a.pdf", 2], ("a.pdf",), None):
            with self.subTest(bad=bad):
                with self.assertRaises(UsageError) as cm:
                    check_values(specs, {"action": "merge", "files": bad})
                self.assertIn("input 'files' must be a list of strings, got", str(cm.exception))
        self.assertEqual(
            check_values(specs, {"action": "merge", "files": ["a", "b"]}),
            {"action": "merge", "files": ["a", "b"]},
        )
        optional = specs_from_toml("m", [{"name": "files", "type": "list"}])
        self.assertEqual(check_values(optional, {}), {"files": []})
        with self.assertRaises(UsageError) as cm:
            check_values(specs, {"action": "merge"})
        self.assertEqual(str(cm.exception), "missing required input 'files'")


class DeclarationTests(unittest.TestCase):
    def bad(self, raw, reason, name="x"):
        with self.assertRaises(ValueError) as cm:
            specs_from_toml("fetch", raw)
        self.assertEqual(str(cm.exception), f"command 'fetch': input '{name}': {reason}")

    def test_bad_declaration_is_refused(self):  # type, default, flag and short
        cases = [
            ("unknown type", [{"name": "x", "type": "path"}], "unknown type 'path'"),
            ("missing type", [{"name": "x"}], "missing 'type'"),
            (
                "duplicate name",
                [{"name": "x", "type": "int", "flag": "--a"}, {"name": "x", "type": "int", "flag": "--b"}],
                "duplicate name",
            ),
            (
                "required with default",
                [{"name": "x", "type": "int", "required": True, "default": 1, "flag": "--x"}],
                "'required' and 'default' cannot be combined",
            ),
            (
                "int default is a string",
                [{"name": "x", "type": "int", "default": "a", "flag": "--x"}],
                "default must be int",
            ),
            (
                "int default is a bool",
                [{"name": "x", "type": "int", "default": True, "flag": "--x"}],
                "default must be int",
            ),
            (
                "string default is an int",
                [{"name": "x", "type": "string", "default": 1, "flag": "--x"}],
                "default must be string",
            ),
            (
                "bool default True",
                [{"name": "x", "type": "bool", "flag": "--x", "default": True}],
                "bool inputs cannot have a default",
            ),
            (
                "bool default False",
                [{"name": "x", "type": "bool", "flag": "--x", "default": False}],
                "bool inputs cannot have a default",
            ),
            (
                "bool default string",
                [{"name": "x", "type": "bool", "flag": "--x", "default": "no"}],
                "bool inputs cannot have a default",
            ),
            (
                "bool required",
                [{"name": "x", "type": "bool", "flag": "--x", "required": True}],
                "bool inputs cannot be required",
            ),
        ]
        cases += [
            (
                "duplicate flag",
                [{"name": "a", "type": "int", "flag": "--x"}, {"name": "x", "type": "int", "flag": "--x"}],
                "duplicate flag '--x'",
            ),
            (
                "duplicate short",
                [
                    {"name": "a", "type": "int", "flag": "--a", "short": "-x"},
                    {"name": "x", "type": "int", "flag": "--b", "short": "-x"},
                ],
                "duplicate flag '-x'",
            ),
            (
                "short without flag",
                [{"name": "x", "type": "string", "short": "-x"}],
                "'short' needs a 'flag'",
            ),
        ]
        for flag in ("-x", "--", "--a b", "x", "---x", "--é"):
            cases.append(
                (
                    f"malformed flag {flag!r}",
                    [{"name": "x", "type": "string", "flag": flag}],
                    f"malformed flag '{flag}'",
                )
            )
        for short in ("x", "--x", "-xy", "-"):
            cases.append(
                (
                    f"malformed short {short!r}",
                    [{"name": "x", "type": "string", "flag": "--x", "short": short}],
                    f"malformed short '{short}'",
                )
            )
        for label, raw, reason in cases:
            with self.subTest(label):
                self.bad(raw, reason)

    def test_list_placement_errors_name_the_input(self):
        cases = [
            (
                "flag",
                [{"name": "x", "type": "list", "flag": "--x"}],
                "a list input cannot have a flag or short",
            ),
            (
                "not last",
                [{"name": "x", "type": "list"}, {"name": "y", "type": "string"}],
                "a list input must be the last positional",
            ),
            (
                "twice",
                [{"name": "w", "type": "list"}, {"name": "x", "type": "list"}],
                "a list input may appear only once",
            ),
            ("default", [{"name": "x", "type": "list", "default": []}], "list inputs cannot have a default"),
        ]
        for label, raw, reason in cases:
            with self.subTest(label):
                with self.assertRaises(ValueError) as cm:
                    specs_from_toml("fetch", raw)
                self.assertIn("input 'x'", str(cm.exception))
                self.assertIn(reason, str(cm.exception))
        # flags after the list are fine; the list is still the last positional
        specs_from_toml("fetch", MERGE)
        self.assertEqual(specs_from_toml("fetch", MERGE)[1], InputSpec("files", "list", True))


def S(name, type="string", **kw):
    return InputSpec(name, type, **kw)


class ParseTests(unittest.TestCase):
    specs = specs_from_toml("fetch", FETCH)

    def ok(self, args, expected):
        self.assertEqual(parse_args(self.specs, args), expected)

    def err(self, args, message, specs=None):
        with self.assertRaises(UsageError) as cm:
            parse_args(self.specs if specs is None else specs, args)
        self.assertEqual(str(cm.exception), message)

    def test_dash_arguments(self):
        cases = [
            (["--", "-weird-url"], {"url": "-weird-url", "retries": 3, "quiet": False}),
            (["-"], {"url": "-", "retries": 3, "quiet": False}),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.ok(args, expected)

    def test_usage_errors_are_refused(self):
        cases = [
            ([], "missing required input 'url'", None),
            (["u", "--verbose"], "unknown flag '--verbose'", None),
            (["u", "--verbose=1"], "unknown flag '--verbose'", None),
            (["u", "-z"], "unknown flag '-z'", None),
            (["u", "extra"], "unexpected argument 'extra'", None),
            (["u", "-o"], "flag '-o' needs a value", None),
            (["u", "--retries"], "flag '--retries' needs a value", None),
            (["u", "--quiet=true"], "flag '--quiet' takes no value", None),
            (["u", "--quiet", "--quiet"], "flag '--quiet' given more than once", None),
            (["u", "-o", "a", "--output", "b"], "flag '--output' given more than once", None),
            (["x"], "unexpected argument 'x'", []),
            (["--x"], "unknown flag '--x'", []),
            (["x"], "input 'n' must be an integer, got 'x'", [S("n", "int")]),
        ]
        for args, message, specs in cases:
            with self.subTest(args=args, specs=specs):
                self.err(args, message, specs=specs)
        self.assertEqual(parse_args([], []), {})

    def test_list_takes_the_rest_of_the_positionals(self):
        specs = specs_from_toml("pdf", MERGE)
        cases = [
            (["merge", "a", "b", "c"], {"action": "merge", "files": ["a", "b", "c"]}),
            (["merge", "-o", "x", "a", "b"], {"action": "merge", "files": ["a", "b"], "out": "x"}),
            (["merge", "a", "-o", "x", "b"], {"action": "merge", "files": ["a", "b"], "out": "x"}),
            (["merge", "--", "-a.pdf"], {"action": "merge", "files": ["-a.pdf"]}),
            (["merge", "a", "--", "-b.pdf", "-o"], {"action": "merge", "files": ["a", "-b.pdf", "-o"]}),
            (
                ["merge", "a", "--out=x", "b"],
                {"action": "merge", "files": ["a", "b"], "out": "x"},
            ),  # --flag=value
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.ok_with(specs, args, expected)
        optional = specs_from_toml("pdf", [MERGE[0], {"name": "files", "type": "list"}])
        self.ok_with(optional, ["info"], {"action": "info", "files": []})
        after_optional = specs_from_toml(
            "pdf", [{"name": "mode", "type": "string"}, {"name": "files", "type": "list"}]
        )
        self.ok_with(
            after_optional, ["m", "a", "b"], {"mode": "m", "files": ["a", "b"]}
        )  # the list starts after the optional
        self.err(["merge"], "missing required input 'files'", specs=specs)
        self.err(["merge", "-o", "x"], "missing required input 'files'", specs=specs)

    def ok_with(self, specs, args, expected):
        self.assertEqual(parse_args(specs, args), expected)


MANIFEST = """\
id = "dev.dock.bad"
version = "0.1.0"
api_version = "2"
[run]
container = {{ cmd = "python3", args = ["/plugin/main.py"] }}
[[commands]]
name = "fetch"
inputs = [ {inputs} ]
"""


if __name__ == "__main__":
    unittest.main()
