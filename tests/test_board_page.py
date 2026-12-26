from __future__ import annotations

from importlib import resources

from swfactory.board import page as board_page_mod
from swfactory.board import template as board_page


def _board_dir():
    return resources.files("swfactory").joinpath("templates/board")


def test_board_parts_exist_are_nonempty_and_under_line_limit() -> None:
    root = _board_dir()
    assert not root.joinpath("board.html").is_file()
    assert len(board_page.PARTS) >= 6

    all_parts = ("page.html", "styles.css", *board_page.PARTS)
    assert len(set(all_parts)) == len(all_parts)
    for rel in all_parts:
        part = root.joinpath(rel)
        assert part.is_file(), f"Missing board part: {rel}"
        text = part.read_text(encoding="utf-8")
        assert text.strip(), f"Empty board part: {rel}"
        assert len(text.splitlines()) < 800, f"Board part exceeds 800 lines: {rel}"


def test_board_template_uses_each_part_once_and_leaves_no_placeholders() -> None:
    root = _board_dir()
    skeleton = root.joinpath("page.html").read_text(encoding="utf-8")
    assert skeleton.count("/*__PART styles.css__*/") == 1
    assert skeleton.count("/*__PART js__*/") == 1

    assembled = board_page.template()
    assert "/*__PART" not in assembled

    css = root.joinpath("styles.css").read_text(encoding="utf-8").removesuffix("\n")
    assert assembled.count(css) == 1
    for rel in board_page.PARTS:
        js = root.joinpath(rel).read_text(encoding="utf-8").removesuffix("\n")
        assert assembled.count(js) == 1, f"Part {rel} not included exactly once"


def test_board_page_embeds_data_and_token() -> None:
    empty = board_page_mod.page()
    assert "__BOARD_DATA__" not in empty
    assert "__BOARD_TOKEN__" not in empty
    assert "const EMBEDDED = null;" in empty
    assert 'const TOKEN = "";' in empty

    live = board_page_mod.page({"tasks": [{"id": "T-1", "note": "<script>&</script>"}]}, "tok-123")
    assert "__BOARD_DATA__" not in live
    assert "__BOARD_TOKEN__" not in live
    assert 'const TOKEN = "tok-123";' in live
    assert '"id": "T-1"' in live
    assert "\\u003cscript\\u003e\\u0026\\u003c/script\\u003e" in live


def test_every_js_file_is_listed_in_parts() -> None:
    listed = {name.removeprefix("js/") for name in board_page.PARTS}
    on_disk = {entry.name for entry in _board_dir().joinpath("js").iterdir() if entry.name.endswith(".js")}
    assert on_disk == listed, "list each templates/board/js/*.js file in board_page.PARTS, in page order"
