"""End to end: main.py over stdio, phase 1 actions."""

import re

import pikepdf
import pytest
from conftest import labels, rotations, text_pdf

USAGE = -32602


def error(r):
    """The message of a failed call, whether it was logged (exit code 1) or answered as an error."""
    return (r.said("error") or [r.answer.get("error", {}).get("message", "")])[0]


def names(out):
    return sorted(p.name for p in out.iterdir())


# bug caught: a wrong page count, size, metadata or text-layer verdict
def test_info_reports_the_document_and_the_text_layer(pdf, pdfs):
    r = pdf({"action": "info", "files": ["b.pdf"]})
    info = r.outputs["info"]
    assert r.code == 0 and info["pages"] == 3 and info["text_layer"] == "yes"
    assert (info["width_pt"], info["height_pt"], info["width_mm"], info["height_mm"]) == (200, 300, 70.6, 105.8)
    assert (info["title"], info["author"], info["encrypted"]) == ("Fixture", "Tester", False)
    assert re.fullmatch(r"1\.\d", info["version"])
    [table] = r.tables
    rows = {row[0]: row[1] for row in table["rows"]}
    assert rows["pages"] == "3" and rows["text layer"] == "yes" and rows["title"] == "Fixture"
    assert pdf({"action": "info", "files": ["image.pdf"]}).outputs["info"]["text_layer"] == "no"
    assert pdf({"action": "info", "files": ["mixed.pdf"]}).outputs["info"]["text_layer"] == "mixed"
    owner = pdf({"action": "info", "files": ["owner.pdf"]})
    assert owner.code == 0 and owner.outputs["info"]["encrypted"] is True and owner.outputs["info"]["pages"] == 2
    assert names(pdf.out) == []


# bug caught: an unknown action is not explained
def test_unknown_action_lists_the_actions(pdf):
    r = pdf({"action": "frobnicate", "files": ["a.pdf"]})
    assert r.error_code == USAGE
    for action in ("info", "merge", "split", "pages", "rotate", "compress", "decrypt", "encrypt", "images"):
        assert action in error(r)
    assert names(pdf.out) == []


# bug caught: wrong argument counts reach the action instead of being a usage error
@pytest.mark.parametrize("inputs", [
    {"action": "info", "files": ["a.pdf", "b.pdf"]},
    {"action": "split", "files": ["a.pdf", "b.pdf"]},
    {"action": "merge", "files": ["a.pdf"]},
    {"action": "pages", "files": ["a.pdf"]},
    {"action": "rotate", "files": ["a.pdf"]},
    {"action": "rotate", "files": ["a.pdf", "45"]},
    {"action": "rotate", "files": ["a.pdf", "90", "b.pdf"]},
    {"action": "info", "files": ["a.pdf"], "every": 2},
    {"action": "merge", "files": ["a.pdf", "b.pdf"], "pages": "1"},
    {"action": "split", "files": ["a.pdf"], "every": 0},
])
def test_wrong_argument_shapes_are_usage_errors(pdf, inputs):
    r = pdf(inputs)
    assert r.error_code == USAGE and error(r).startswith("pdf: ")
    assert names(pdf.out) == []


# bug caught: merged pages out of order, dropped, or a lone file accepted
def test_merge_keeps_the_order_of_the_arguments(pdf):
    r = pdf({"action": "merge", "files": ["a.pdf", "b.pdf", "c.pdf"]})
    assert r.code == 0 and r.outputs == {"file": "a-merged.pdf"}
    assert labels(pdf.out / "a-merged.pdf") == ["A1", "A2", "B1", "B2", "B3", "C1"]
    assert re.fullmatch(r"wrote a-merged\.pdf \(6 pages, [\d.]+ (B|KB|MB)\)", r.said("info")[-1]), r.said()
    pdf({"action": "merge", "files": ["c.pdf", "a.pdf"], "out": "ca"})
    assert labels(pdf.out / "ca.pdf") == ["C1", "A1", "A2"]
    assert names(pdf.out) == ["a-merged.pdf", "ca.pdf"]  # no .part left behind


# bug caught: wrong chunking, names, or a split that writes into an existing folder
def test_split_writes_a_new_folder_of_files(pdf):
    r = pdf({"action": "split", "files": ["b.pdf"]})
    assert r.code == 0
    assert r.outputs["files"] == [f"b-pages/b-00{i}.pdf" for i in (1, 2, 3)]
    assert [labels(pdf.out / f) for f in r.outputs["files"]] == [["B1"], ["B2"], ["B3"]]
    assert names(pdf.out / "b-pages") == ["b-001.pdf", "b-002.pdf", "b-003.pdf"]
    r = pdf({"action": "split", "files": ["five.pdf"], "every": 2})  # a different stem
    assert [labels(pdf.out / f) for f in r.outputs["files"]] == [["P1", "P2"], ["P3", "P4"], ["P5"]]
    again = pdf({"action": "split", "files": ["b.pdf"]})  # the folder clash
    assert again.outputs["files"][0] == "b-pages-1/b-001.pdf"
    assert names(pdf.out / "b-pages") == ["b-001.pdf", "b-002.pdf", "b-003.pdf"]


# bug caught: ranges applied in the wrong order, or a bad range leaving a file
def test_pages_extracts_the_range_in_the_given_order(pdf):
    r = pdf({"action": "pages", "files": ["five.pdf", "3-4,1"]})
    assert r.outputs == {"file": "five-pages.pdf"} and labels(pdf.out / "five-pages.pdf") == ["P3", "P4", "P1"]
    for bad in ("0", "6", "x-2"):
        r = pdf({"action": "pages", "files": ["five.pdf", bad]})
        assert r.code == 1 and f"'{bad}'" in error(r)
    assert names(pdf.out) == ["five-pages.pdf"]


# bug caught: rotation replaced instead of added, wrong pages rotated, or no wrap at 360
def test_rotate_adds_to_the_current_rotation(pdf, tmp_path):
    r = pdf({"action": "rotate", "files": ["five.pdf", "90"], "pages": "2-3"})
    assert r.outputs == {"file": "five-rotated.pdf"}
    assert rotations(pdf.out / "five-rotated.pdf") == [0, 90, 90, 0, 0]
    assert labels(pdf.out / "five-rotated.pdf") == ["P1", "P2", "P3", "P4", "P5"]
    r = pdf({"action": "rotate", "files": ["five-rotated.pdf", "270"], "pages": "3-"}, in_dir=pdf.out)
    assert rotations(pdf.out / "five-rotated-rotated.pdf") == [0, 90, 0, 270, 270]
    r = pdf({"action": "rotate", "files": ["a.pdf", "180"], "out": "all"})
    assert rotations(pdf.out / "all.pdf") == [180, 180]


# bug caught: a file replaced, a path accepted in -o, or -o honoured by split
def test_output_names(pdf):
    assert pdf({"action": "pages", "files": ["five.pdf", "1"], "out": "report"}).outputs == {"file": "report.pdf"}
    assert pdf({"action": "pages", "files": ["five.pdf", "2"], "out": "report.pdf"}).outputs == {"file": "report-1.pdf"}
    assert labels(pdf.out / "report.pdf") == ["P1"]
    r = pdf({"action": "pages", "files": ["five.pdf", "2"], "out": "a/b"})
    assert r.code == 1 and "no slash" in error(r)
    r = pdf({"action": "split", "files": ["b.pdf"], "out": "x"})
    assert r.error_code == USAGE and "split" in error(r)
    assert names(pdf.out) == ["report-1.pdf", "report.pdf"]


# bug caught: a cancel during a big merge still publishes a file or leaves a part behind
def test_cancel_during_a_big_merge_leaves_no_file(pdf, tmp_path):
    big = tmp_path / "in"
    big.mkdir()
    with pikepdf.open(text_pdf(big / "page.pdf", ["X"])) as doc:
        for _ in range(3000):
            doc.pages.append(doc.pages[0])
        doc.save(big / "big.pdf")
    s = pdf.start({"action": "merge", "files": ["big.pdf"] * 3}, in_dir=big)
    s.wait_for_log("merging")
    s.cancel()
    r = s.finish()
    assert r.error_code == -32800
    assert names(pdf.out) == []


# bug caught: a traceback or an unclear message for a file that is not a PDF
@pytest.mark.parametrize("name", ["truncated.pdf", "random.pdf"])
def test_unreadable_inputs_fail_with_one_line(pdf, name):
    r = pdf({"action": "info", "files": [name]})
    assert r.code == 1 and error(r).startswith(f"pdf: {name} is damaged or truncated (") and "\n" not in error(r)
    assert "Traceback" not in "".join(m for _, m in r.logs)
    missing = pdf({"action": "info", "files": ["nope.pdf"]})
    assert missing.code == 1 and "nope.pdf" in error(missing)
    outside = pdf({"action": "info", "files": ["../x.pdf"]})
    assert outside.code == 1 and "inside the in folder" in error(outside)


# bug caught: a limit that is not applied, or one that does not name itself
def test_limits_on_bytes_pages_and_merge_total(pdf, pdfs, tmp_path):
    r = pdf({"action": "info", "files": ["five.pdf"]}, env={"DOCK_PDF_MAX_BYTES": "100"})
    assert r.code == 1 and "DOCK_PDF_MAX_BYTES=100" in error(r)
    r = pdf({"action": "info", "files": ["five.pdf"]}, env={"DOCK_PDF_MAX_PAGES": "4"})
    assert r.code == 1 and "5 pages" in error(r) and "DOCK_PDF_MAX_PAGES=4" in error(r)
    size = (pdfs / "a.pdf").stat().st_size
    r = pdf({"action": "merge", "files": ["a.pdf"] * 5}, env={"DOCK_PDF_MAX_BYTES": str(size)})
    assert r.code == 1 and "DOCK_PDF_MAX_BYTES" in error(r) and "merge" in error(r)
    ok = pdf({"action": "merge", "files": ["a.pdf"] * 4}, env={"DOCK_PDF_MAX_BYTES": str(size)})
    assert ok.code == 0
    empty = tmp_path / "in"
    empty.mkdir()
    pikepdf.new().save(empty / "zero.pdf")
    r = pdf({"action": "info", "files": ["zero.pdf"]}, in_dir=empty)
    assert r.code == 1 and "zero.pdf has no pages" in error(r)



# bug caught: merging is slow (for example by copying every page through a text round trip)
def test_merging_ten_files_of_ten_pages_is_fast(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    for i in range(10):
        text_pdf(src / f"f{i}.pdf", [f"F{i}-{n}" for n in range(10)])
    r = pdf({"action": "merge", "files": [f"f{i}.pdf" for i in range(10)]}, in_dir=src)
    assert r.code == 0 and r.seconds < 5, r.seconds
    assert len(labels(pdf.out / "f0-merged.pdf")) == 100


# bug caught: a truncated file is silently repaired, so merge, split and pages write a shortened document
@pytest.mark.parametrize("inputs", [
    {"action": "merge", "files": ["a.pdf", "cut.pdf"]},
    {"action": "split", "files": ["cut.pdf"]},
    {"action": "pages", "files": ["cut.pdf", "1"]},
    {"action": "rotate", "files": ["cut.pdf", "90"]},
])
def test_a_truncated_file_fails_unless_only_described(pdf, inputs):
    r = pdf(inputs)
    assert r.code == 1 and "cut.pdf is damaged or truncated (" in error(r)
    assert names(pdf.out) == []


def test_info_recovers_a_truncated_file_and_says_so(pdf):
    r = pdf({"action": "info", "files": ["cut.pdf"]})
    assert r.code == 0 and r.outputs["info"]["recovered"] is True
    rows = {row[0]: row[1] for row in r.tables[0]["rows"]}
    assert rows["recovered"] == "yes (may be incomplete)"
    ok = {row[0] for row in pdf({"action": "info", "files": ["a.pdf"]}).tables[0]["rows"]}
    assert "recovered" not in ok


# bug caught: output size depends on the request, not on the limits
def test_merge_is_capped_by_total_pages_and_file_count(pdf):
    r = pdf({"action": "merge", "files": ["a.pdf", "b.pdf"]}, env={"DOCK_PDF_MAX_PAGES": "4"})  # 2 + 3 pages
    assert r.code == 1 and "DOCK_PDF_MAX_PAGES=4" in error(r) and names(pdf.out) == []
    r = pdf({"action": "merge", "files": ["a.pdf"] * 201})
    assert r.error_code == USAGE and "200" in error(r)


def test_a_range_over_the_page_limit_fails_early(pdf):
    r = pdf({"action": "pages", "files": ["five.pdf", "1-5," * 30]}, env={"DOCK_PDF_MAX_PAGES": "100"})
    assert r.code == 1 and "DOCK_PDF_MAX_PAGES=100" in error(r) and names(pdf.out) == []


# bug caught: a long input name makes the split part names too long to create
def test_split_with_a_long_input_name(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    long = "n" * 240
    text_pdf(src / f"{long}.pdf", ["A", "B"])
    r = pdf({"action": "split", "files": [f"{long}.pdf"]}, in_dir=src)
    assert r.code == 0 and len(r.outputs["files"]) == 2, r.said()
    assert all(len(f.split("/")[1].encode()) <= 255 for f in r.outputs["files"])


# bug caught: control or bidi characters of a file name reach the output names or the log
def test_odd_characters_in_names_do_not_reach_outputs_or_log(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    text_pdf(src / "we\x07ird\u202ename.pdf", ["A"])
    r = pdf({"action": "pages", "files": ["we\x07ird\u202ename.pdf", "1"]}, in_dir=src)
    assert r.code == 0 and r.outputs == {"file": "we irdname-pages.pdf"}
    assert all(ch not in "".join(r.said()) for ch in "\x07\u202e")
    r = pdf({"action": "split", "files": ["we\x07ird\u202ename.pdf"]}, in_dir=src)
    assert r.outputs["folder"] == "we irdname-pages" and "\x07" not in "".join(r.said())


# bug caught: the owner restrictions of an input vanish without a warning
@pytest.mark.parametrize("inputs", [
    {"action": "rotate", "files": ["owner.pdf", "90"]},
    {"action": "pages", "files": ["owner.pdf", "1"]},
    {"action": "merge", "files": ["owner.pdf", "a.pdf"]},
    {"action": "split", "files": ["owner.pdf"]},
])
def test_owner_restrictions_dropped_warn(pdf, inputs):
    r = pdf(inputs)
    assert r.code == 0
    assert "owner.pdf had owner restrictions (printing/copying); the new file has none" in r.said("warn")


# bug caught: a symlink in the in folder leads outside it
def test_a_symlink_out_of_the_in_folder_is_refused(pdf, pdfs, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    (src / "link.pdf").symlink_to(pdfs / "a.pdf")
    r = pdf({"action": "info", "files": ["link.pdf"]}, in_dir=src)
    assert r.code == 1 and "inside the in folder" in error(r)
