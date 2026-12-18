"""Coverage for the line command grammar used by the autonomous agent."""

from macroni.commands import Command, Rejected, parse_all, parse_line


def test_parse_coordinate_commands_and_normalize_smart_quotes():
    click = parse_line("click(12.6, -4.2)", index=3)
    assert isinstance(click, Command)
    assert click.verb == "click"
    assert click.args == {"x": 13, "y": -4, "button": "left", "clicks": 1}
    assert click.index == 3

    assert parse_line("double 1 2").args["clicks"] == 2
    assert parse_line("right_click 1 2").args["button"] == "right"
    assert parse_line("move -2 3.5").args == {
        "x": -2,
        "y": 4,
        "button": "left",
        "clicks": 1,
    }
    assert parse_line("drag 1 2 3 4").args == {"x1": 1, "y1": 2, "x2": 3, "y2": 4}
    assert parse_line("scroll 1 2 -3 4").args == {"x": 1, "y": 2, "dx": -3, "dy": 4}
    assert parse_line("say “hello”").args == {"text": "hello"}


def test_parse_text_key_and_element_commands():
    assert parse_line(r'type "line\nnext"').args == {"text": "line\nnext"}
    assert parse_line("press ENTER").args == {"key": "enter"}
    assert parse_line("hotkey cmd + c").args == {"keys": ("cmd", "c")}
    assert parse_line('find_element "Save"').args == {"label": "Save"}
    assert parse_line('click_element "#4"').args == {"element_id": "#4"}
    assert parse_line('open "Safari"').args == {"text": "Safari"}
    assert parse_line('wait_until "Ready"').args == {"text": "Ready"}
    assert parse_line('done "finished"').args == {"text": "finished"}
    assert parse_line("wait 100.5").args == {"ms": 100}


def test_parser_ignores_prose_and_comments_and_rejects_bad_commands():
    assert parse_line("") is None
    assert parse_line("  # comment") is None
    assert parse_line("// comment") is None
    assert parse_line("The screen is ready") is None
    assert parse_line("click").reason == "click needs X Y"
    assert parse_line("drag 1 2").reason == "drag needs X1 Y1 X2 Y2"
    assert parse_line("scroll 1 2 3").reason == "scroll needs X Y DX DY"
    assert parse_line("wait later").reason == "wait needs MS"
    assert parse_line("type").reason == "type needs text"
    assert parse_line("find_element Send").reason.startswith("find_element needs quoted")
    assert parse_line("click_element Save").reason.startswith("click_element needs quoted")
    assert parse_line("hotkey cmd").reason.startswith("hotkey needs at least two")
    assert parse_line('open ""').reason.startswith("open needs an app")
    assert parse_line("mystery 1") is None
    assert isinstance(parse_line("click"), Rejected)


def test_parse_all_preserves_source_and_increments_command_indexes():
    parsed = parse_all('prose\nclick 1 2\n# note\nsay "done"')
    assert len(parsed) == 2
    assert parsed[0].index == 0
    assert parsed[1].index == 1
    assert parsed[1].as_written == 'say "done"'
