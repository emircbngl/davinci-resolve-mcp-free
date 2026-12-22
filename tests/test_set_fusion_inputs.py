"""set_fusion_inputs: words, numbers and points of a title on the timeline, through the real
snippet in the bridge."""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, control, mcp_server
from resolve_pilot.lua_snippets import library as lua

In = mcp_server.FusionInput

# A template group as Resolve publishes one: two captions (the second shown through a
# Follower that holds the words), a size, a position, and inputs that must not be touched.
GROUP = r"""
local item = rp.timeline().tracks.video[1][2]
item.mpi, item.path = nil, nil
mock.writes = {}
local function val(v) return function() return v end end
local function node(name, id, pins, values)
  local t = {Name = name, ID = id, values = values}
  function t:GetInputList() return pins end
  function t:GetInput(k) return self.values[k] end
  function t:SetInput(k, v)
    mock.writes[#mock.writes + 1] = name .. "." .. k
    if not (mock.stubborn == k) then self.values[k] = v end
    return true
  end
  return t
end
local function pin(id, kind, label, control, more)
  local p = {GetAttrs = val({INPS_ID = id, INPS_DataType = kind, INPS_Name = label,
                             INPID_InputControl = control}),
             GetConnectedOutput = val(nil), GetExpression = val(nil)}
  for k, v in pairs(more or {}) do p[k] = v end
  return p
end
local function driven(by) return {GetConnectedOutput = val({GetTool = val(by)})} end
local follower = node("Follower1", "StyledTextFollower",
  {pin("Text", "Text", "Text", "TextEditControl"), pin("Delay", "Number", "Delay")}, {Text = "SAMPLE", Delay = 3})
local curve = {Name = "ThirdAngle", ID = "BezierSpline"}
local group = node("Third", "GroupOperator", {
  pin("Input1", "Text", "Styled Text", "TextEditControl"),
  pin("Input21", "Text", "Styled Text", "TextEditControl", driven(follower)),
  pin("Input8", "Number", "Size"), pin("Input9", "Point", "Center"),
  pin("Input10", "Number", "Angle", nil, driven(curve)),
  pin("Input11", "Number", "Speed", nil, driven({Name = "Publish2", ID = "PublishNumber"})),
  pin("Input12", "Number", "Width", nil, {GetExpression = val("Input8 * 2")}),
  pin("Input13", "Text", "Font", "FontFileControl"),
  pin("Comments", "Text", "Comments", "TextEditControl"),
  pin("FrameRenderScript", "Text", "Frame Render Script", "TextEditControl"), __flags = 1,
}, {Input1 = "BIG", Input21 = "SAMPLE", Input8 = 0.1, Input9 = {0.5, 0.5, 0}, Input10 = 0, Input13 = "Open Sans"})
local inner = node("LargeText", "TextPlus", {pin("StyledText", "Text", "Styled Text", "TextEditControl")},
  {StyledText = {Value = "BIG", Array = {}}})
mock.nodes = {group, inner, follower, curve, __flags = 1}
item.comp = {GetToolList = function() return mock.nodes end}
mock.group, mock.follower, mock.item = group, follower, item
"""


@pytest.fixture
def third(live_bridge, monkeypatch):
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))
    assert bridge.exec_lua(GROUP).ok


def lua_value(code):
    reply = bridge.exec_lua("return " + code)
    assert reply.ok, reply.error
    return reply.result


def put(*inputs, **params):
    return mcp_server.set_fusion_inputs(index=1, inputs=list(inputs), **params)


def test_words_size_and_place_in_one_call(third):
    out = put(In(input="Input1", text='Ayşe "Işık" Yılmaz\nÇöp ]] ğüşiöç'), In(input="Input8", value=.2),
              In(input="Input9", point=[.25, .75]))
    assert out["ok"] and out["fusion_tool"] == "Third" and out["mismatched"] == []
    assert out["inputs"][0] == {"input": "Input1", "label": "Styled Text", "previous": "BIG",
                                "value": 'Ayşe "Işık" Yılmaz\nÇöp ]] ğüşiöç'}
    assert out["inputs"][2]["previous"] == [.5, .5] and out["inputs"][2]["value"] == [.25, .75]
    assert lua_value("mock.group.values.Input8") == .2


def test_an_animated_caption_is_written_where_its_words_are(third):
    """Writing the driven input itself would cut the letter-by-letter animation off."""
    out = put(In(input="Input21", text="Rehber"))
    assert out["ok"] and out["inputs"][0]["through"] == "Follower1" and out["inputs"][0]["previous"] == "SAMPLE"
    assert lua_value("mock.writes") == ["Follower1.Text"]


@pytest.mark.parametrize("row, reason", [
    (In(input="Input10", value=5), "animated"),
    (In(input="Input11", value=5), "Publish2 drives it"),
    (In(input="Input12", value=5), "expression"),
    (In(input="FrameRenderScript", text="os.exit()"), "not a caption"),
    (In(input="Comments", text="x"), "not a caption"),
    (In(input="Input13", text="Arial"), "not a caption"),
    (In(input="Input8", text="big"), "Number input"),
    (In(input="Input1", value=3), "Text input"),
    (In(input="Input99", text="x"), "no such input"),
])
def test_one_refused_input_and_nothing_is_written(third, row, reason):
    out = put(In(input="Input1", text="New") if row.input != "Input1" else In(input="Input8", value=.3), row)
    assert out["ok"] is False and out["refused"][0]["input"] == row.input
    assert reason in out["refused"][0]["reason"] and reason in out["error"]
    assert lua_value("#mock.writes") == 0


def test_a_wrong_name_comes_back_with_the_captions(third):
    assert put(In(input="StyledText", text="x"))["refused"][0]["similar"] == ["Input1", "Input21"]
    assert put(In(input="size", value=1))["refused"][0]["similar"] == ["Input8"]


def test_a_value_resolve_did_not_keep_is_reported(third):
    lua_value('(function() mock.stubborn = "Input8" return true end)()')
    out = put(In(input="Input8", value=.4), In(input="Input1", text="New"))
    assert out["ok"] is False and out["mismatched"] == [{"input": "Input8", "requested": .4, "actual": .1}]


def test_which_tool_is_meant(third):
    out = put(In(input="StyledText", text="x"), fusion_tool="LargeText")
    assert out["ok"] and out["inputs"][0]["previous"] == "BIG"   # styled text reads as its words
    bridge.exec_lua("table.remove(mock.nodes, 1)")   # no group: the only Text+
    assert put(In(input="StyledText", text="y"))["fusion_tool"] == "LargeText"
    bridge.exec_lua('mock.nodes[#mock.nodes + 1] = {Name = "Small", ID = "TextPlus"}')
    out = put(In(input="StyledText", text="z"))
    assert out["ok"] is False and "fusion_tool" in out["error"] and "Small (TextPlus)" in out["tools"]


def test_video_clips_and_compounds_are_refused(third):
    assert "video clip" in mcp_server.set_fusion_inputs(index=0, inputs=[In(input="Size", value=1)])["error"]
    bridge.exec_lua("mock.item.comp = nil; mock.item.GetMediaPoolItem = function() return nil end")
    assert "compound" in put(In(input="Input1", text="x"))["error"]


@pytest.mark.parametrize("values", [
    [], [("", "x")], [("A", "x"), ("A", "y")], [("A", True)], [("A", float("nan"))],
    [("A", [1, 2, 3])], [("A", "bell\x07")],
])
def test_bad_arguments(values):
    with pytest.raises(ValueError):
        lua.snippet_set_fusion_inputs(1, 0, values)


def test_exactly_one_kind_of_value():
    with pytest.raises(ValueError, match="exactly one"):
        mcp_server.set_fusion_inputs(index=0, inputs=[In(input="A", text="x", value=1)], channel="manual")
