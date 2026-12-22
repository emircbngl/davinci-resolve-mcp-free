"""list_fusion_templates: Resolve's template files read from disk, without Resolve."""
from __future__ import annotations

import zipfile

import pytest

from resolve_pilot import fusion_templates as ft
from resolve_pilot import mcp_server

# The shapes Resolve 21.2.0's own templates use, cut down.
LOWER_THIRD = """{
	Tools = ordered() {
		GlitchThird = GroupOperator {
			Inputs = ordered() {
				LargeText = InstanceInput { SourceOp = "LargeText", Source = "LargeText", Page = "Controls", },
				Input1 = InstanceInput { SourceOp = "LargeText", Source = "StyledText", },
				Input2 = InstanceInput { SourceOp = "LargeText", Source = "Font", },
				Input21 = InstanceInput { SourceOp = "SmallText", Source = "StyledText", },
			},
			Tools = ordered() {
				LargeText = TextPlus { Inputs = { Size = Input { Value = 0.1, },
					StyledText = Input { Value = "SAMPLE \\"BIG\\" } TEXT", }, }, },
				SmallText = TextPlus { Inputs = { StyledText = Input { SourceOp = "Follower1", Source = "StyledText", }, }, },
				Follower1 = StyledTextFollower { Inputs = { Delay = Input { Value = 3, },
					Text = Input { Value = StyledText { Value = "SAMPLE" }, }, }, },
			},
		}
	},
	ActiveTool = "GlitchThird"
}"""
PLAIN = """{ Tools = ordered() { Template = TextPlus { Inputs = {
	Font = Input { Value = "Open Sans", }, StyledText = Input { Value = "SAMPLE\\nTEXT", }, }, } } }"""
TWO_LINES = """{ Tools = ordered() { Template = MultiText { Inputs = {
	["Text1.StyledText"] = Input { Value = "SUB", }, ["Text1.Font"] = Input { Value = "Open Sans", },
	["Text2.StyledText"] = Input { Value = "MAIN", }, }, } } }"""
PUBLISHED = """{ Tools = ordered() { Offset = GroupOperator { Inputs = ordered() {
	Input4 = InstanceInput { SourceOp = "mainText", Source = "StyledText", }, },
	Tools = ordered() { mainText = TextPlus { Inputs = { StyledText = Input { SourceOp = "Publish1", Source = "Value", }, }, },
	Publish1 = PublishText { Inputs = { Value = Input { Value = "SHARED", }, }, }, }, } } }"""


@pytest.fixture
def library(tmp_path, monkeypatch):
    own, user = tmp_path / "own", tmp_path / "user"
    own.mkdir()
    with zipfile.ZipFile(own / "Templates.drfx", "w") as z:
        z.writestr("Edit/Titles/Glitch Lower Third.setting", LOWER_THIRD)
        z.writestr("Edit/Titles/Subtitles/Simple White.setting", PLAIN)
        z.writestr("Edit/Titles/Two Lines.setting", TWO_LINES)
        z.writestr("Edit/Titles/Outline.setting", PUBLISHED)
        z.writestr("Edit/Transitions/Wipe.setting", "{ Tools = ordered() { W = GroupOperator { } } }")
        z.writestr("Edit/Titles/Glitch.png", b"thumbnail")
        z.writestr("__MACOSX/Edit/Titles/._Two Lines.setting", b"resource fork")
        z.writestr("Fusion/Tools/Not an edit template.setting", PLAIN)
    (user / "Edit/Titles/Kanal").mkdir(parents=True)
    (user / "Edit/Titles/Kanal/Açılış.setting").write_text(PLAIN, encoding="utf-8")
    (user / "broken.drfx").write_bytes(b"not a zip")
    monkeypatch.setattr(ft, "template_roots", lambda: [(own, "resolve"), (user, "user")])
    return own


def test_every_kind_is_found_and_junk_is_not(library):
    assert [r["name"] for r in ft.templates("title")] == [
        "Açılış", "Glitch Lower Third", "Outline", "Simple White", "Two Lines"]
    assert [r["name"] for r in ft.templates("transition")] == ["Wipe"] and ft.templates("effect") == []
    out = mcp_server.list_fusion_templates()
    mine = out["templates"][0]
    assert (mine["name"], mine["category"], mine["source"]) == ("Açılış", "Kanal", "user")
    assert "source" not in out["templates"][1]   # Resolve's own


def test_text_inputs_come_from_the_file(library):
    rows = {r["name"]: r for r in ft.templates("title")}
    third = rows["Glitch Lower Third"]
    assert third["fusion_tool"] == "GlitchThird"
    # The published "LargeText" is a heading, not the tool of that name; Font is no caption;
    # a quote and a brace inside the text do not end it.
    assert third["text_inputs"] == [
        {"input": "Input1", "of": "LargeText", "default": 'SAMPLE "BIG" } TEXT'},
        {"input": "Input21", "of": "SmallText", "default": "SAMPLE", "driven_by": "StyledTextFollower"}]
    assert rows["Simple White"]["text_inputs"] == [{"input": "StyledText", "default": "SAMPLE\nTEXT"}]
    assert [t["input"] for t in rows["Two Lines"]["text_inputs"]] == ["Text1.StyledText", "Text2.StyledText"]
    assert rows["Outline"]["text_inputs"] == [
        {"input": "Input4", "of": "mainText", "default": "SHARED", "driven_by": "PublishText"}]


def test_search_pages_and_suggestions(library):
    out = mcp_server.list_fusion_templates(query="THIRD glitch")
    assert [t["name"] for t in out["templates"]] == ["Glitch Lower Third"]
    assert [t["name"] for t in mcp_server.list_fusion_templates(query="subtitles")["templates"]] == ["Simple White"]
    page = mcp_server.list_fusion_templates(limit=2)
    assert page["total"] == 5 and page["next_offset"] == 2
    assert "next_offset" not in mcp_server.list_fusion_templates(limit=2, offset=4)
    assert mcp_server.list_fusion_templates(query="Outlien")["similar"] == ["Outline"]


def test_a_changed_bundle_is_read_again(library):
    assert len(ft.templates("transition")) == 1
    with zipfile.ZipFile(library / "Templates.drfx", "a") as z:
        z.writestr("Edit/Transitions/Second.setting", "{ Tools = ordered() { S = GroupOperator { } } }")
    assert len(ft.templates("transition")) == 2


def test_no_resolve_on_this_computer(monkeypatch):
    monkeypatch.setattr(ft, "template_roots", lambda: [])
    out = mcp_server.list_fusion_templates()
    assert out["total"] == 0 and "installed" in out["note"]
