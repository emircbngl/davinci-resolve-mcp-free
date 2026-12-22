"""inspect_fusion runs read-only through the bridge or as a manual Lua snippet."""
from __future__ import annotations

import asyncio
import json

import pytest

from resolve_pilot import bridge, mcp_server
from resolve_pilot.lua_snippets import library as lua
from tests.test_server_e2e import connect


def execute(code):
    reply = bridge.exec_lua(code)
    assert reply.ok, reply.error
    return reply.result


# Published labels need not be unique. Input:GetKeyFrames() returns frame
# numbers as values, unlike the frame-keyed table returned by a spline.
GRAPH = r"""
local item = rp.timeline().tracks.video[1][2]
mock.add_transition()
local function val(v) return function() return v end end
local function pin(id, kind, label, control)
  return {GetAttrs=val({INPS_ID=id, INPS_DataType=kind, INPS_Name=label, INPID_InputControl=control}),
          GetConnectedOutput=val(nil), GetExpression=val(nil), GetKeyFrames=val({__flags=1})}
end
local pins = {
  [10]=pin("Input7", "Text", "样式文本", "TextEditControl"),
  [42]=pin("Input9", "Text", "样式文本", "TextEditControl"),
  Comments=pin("Comments", "Text", "Comments", "TextEditControl"),
  Folder=pin("Path", "Text", "File", "FileControl"),
  Frame=pin("FrameRenderScript", "Text", "Script", "TextEditControl"),
  Size=pin("Size", "Number"), Center=pin("Center", "Point"),
  Busy=pin("Busy", "Number"), Unknown=pin("Unknown", "Number"),
  Driven=pin("Driven", "Number"), Keys=pin("Keys", "Number"), __flags=1
}
pins.Unknown.GetExpression=nil
pins.Busy.GetExpression=val("hidden expression")
pins.Keys.GetKeyFrames=val({[1]=12,[2]=0,[3]=3,__flags=1})
pins.Driven.GetConnectedOutput=val({
  GetTool=val({Name="SizeCurve", ID="BezierSpline"}), GetAttrs=val({OUTS_ID="Value"})})
pins.Driven.GetKeyFrames=val({0,4})
local values={Input7="主标题", Input9="A\nB\nC", Size=0, Center={.5,.2,0,__flags=1}}
mock.reads=0
local group={GetAttrs=val({TOOLS_RegID="GroupOperator", TOOLS_Name="Title"}),
  GetInputList=val(pins),
  GetInput=function(_,id) mock.reads=mock.reads+1; return values[id] or "private" end}
local nodes={[6]=group, A={Name="A", ID="Merge"}, [9]={Name="Text",ID="TextPlus"},__flags=1}
local comp={GetToolList=val(nodes),GetAttrs=val({COMPN_RenderStart=10,COMPN_RenderEnd=81})}
item.GetFusionCompCount=val(1)
item.GetFusionCompByIndex=function(_,i) mock.last_comp=i;return comp end
item.GetUniqueId=val("clip-id")
item.GetFusionCompNameList=val({"First","Second",__flags=1})
item.comp=comp
mock.item, mock.nodes, mock.pins, mock.values=item,nodes,pins,values
"""


@pytest.fixture
def graph(live_bridge):
    execute(GRAPH)


def inspect(**params):
    return mcp_server.inspect_fusion(index=1, channel="bridge", **params)


@pytest.mark.parametrize("change", [
    {"track": 0}, {"index": -1}, {"index": True}, {"comp_index": 0}, {"limit": 51},
    {"offset": -1}, {"limit": 0}, {"input": "Size"}, {"include_values": True},
    {"fusion_tool": " "}, {"fusion_tool": "T", "input": "Size", "offset": 1},
    {"fusion_tool": "T", "include_values": "false"},
])
def test_validate_even_when_rendered_by_name(change):
    with pytest.raises(ValueError):
        lua.render_snippet("inspect_fusion", {"index": 0, **change})


def test_manual_escapes_names_and_reports_no_live_result():
    name = 'Name" }; error("x") --'
    result = mcp_server.inspect_fusion(index=0, fusion_tool=name, channel="manual")
    assert result["ok"] is None
    assert lua.lua_string(name) in result["lua_code"]


@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_nodes_on_second_clip_skip_transitions_and_page_stably(graph, live_bridge):
    out = inspect(limit=2)
    assert out["ok"] and out["item"] == "B" and out["clip_id"] == "clip-id"
    assert (out["render_start"], out["render_end"]) == (10, 81)
    assert out["total"] == 3 and out["next_offset"] == 2
    assert out["tools"] == [{"name": "Title", "reg_id": "GroupOperator"},
                            {"name": "Text", "reg_id": "TextPlus"}]
    tail = inspect(offset=out["next_offset"])
    assert "next_offset" not in tail and tail["tools"] == [{"name": "A", "reg_id": "Merge"}]
    assert execute("return mock.reads") == 0


def test_drivers_connections_and_opt_in_values(graph):
    controls = inspect(fusion_tool="Title")
    assert [i["id"] for i in controls["inputs"][:2]] == ["Input7", "Input9"]
    assert execute("return mock.reads") == 0
    out = inspect(fusion_tool="Title", include_values=True)
    assert "private" not in json.dumps(out) and "hidden expression" not in json.dumps(out)
    fields = {i["id"]: i for i in out["inputs"]}
    assert fields["Input7"]["value"] == "主标题"
    assert fields["Input9"]["value"] == "A\nB\nC"
    assert fields["Center"]["value"] == [.5, .2] and fields["Size"]["value"] == 0
    assert fields["Busy"]["driver"] == "expression"
    assert fields["Unknown"]["driver"] == "unknown"
    assert fields["Keys"]["driver"] == "keyed"
    assert fields["Keys"]["key_count"] == 3 and fields["Keys"]["last_key"] == 12
    pin = fields["Driven"]
    assert pin["driver"] == "connected"
    assert pin["source"] == {"name": "SizeCurve", "reg_id": "BezierSpline", "output": "Value"}
    assert (pin["key_count"], pin["first_key"], pin["last_key"]) == (2, 0, 4)
    assert execute("return mock.reads") == 4
    manual = lua.snippet_inspect_fusion(index=1, fusion_tool="Title", input="Driven")
    reply = bridge.exec_lua("local rp=nil\n" + manual)
    assert reply.ok and "SizeCurve" in reply.output and "keys 0..4" in reply.output


def test_single_input_and_unknown_or_oversize_values(graph):
    execute('mock.values.Input9=string.rep("雪", 200)')
    out = inspect(fusion_tool="Title", input="Input9", include_values=True)
    assert out["total"] == 1 and out["inputs"][0]["value_omitted"]
    assert "value" not in out["inputs"][0]
    execute('mock.pins.Size.GetKeyFrames=function() error("missing") end')
    pin = inspect(fusion_tool="Title", input="Size", include_values=True)["inputs"][0]
    assert pin["driver"] == "unknown" and "value" not in pin
    assert not inspect(fusion_tool="Title", input="size")["ok"]
    assert not inspect(fusion_tool="title")["ok"]


def test_composition_choice_and_missing_clip(graph):
    assert not mcp_server.inspect_fusion(index=2, channel="bridge")["ok"]
    execute("mock.item.GetFusionCompCount=function() return 2 end")
    choice = inspect()
    assert choice["ok"] is False and choice["compositions"][1] == {"comp_index": 2, "name": "Second"}
    assert not inspect(comp_index=3)["ok"]
    assert execute("return mock.last_comp==nil")
    assert inspect(comp_index=2)["ok"] and execute("return mock.last_comp") == 2
    execute("mock.item.GetFusionCompCount=function() return 0 end")
    none = inspect()
    assert not none["ok"] and none["comp_count"] == 0 and "compound" in none["error"]


def test_key_times_also_in_seconds_from_the_clip_start(graph):
    """The composition starts before a trimmed title; keyframe_fusion counts from the title."""
    execute("mock.item.left, mock.item.path, mock.item.mpi = 24, nil, nil")
    pin = inspect(fusion_tool="Title", input="Keys")["inputs"][0]
    assert (pin["first_key"], pin["last_key"]) == (0, 12)
    assert (pin["first_key_seconds"], pin["last_key_seconds"]) == (-1, -.5)
    assert "first_key_seconds" not in inspect(fusion_tool="Title", input="Size")["inputs"][0]
    # Since 21.2.1 the title has no left offset: its composition starts at the trimmed frame.
    execute("""mock.resolve_21_2_2()
        mock.item.comp.GetAttrs = function() return {COMPN_RenderStart = 6} end""")
    pin = inspect(fusion_tool="Title", input="Keys")["inputs"][0]
    assert (pin["first_key_seconds"], pin["last_key_seconds"]) == (-.25, .25)


def test_a_template_group_comes_before_the_groups_inside_it(graph):
    execute("""mock.nodes.g = {Name = "Whole", ID = "GroupOperator"}
        mock.nodes.h = {Name = "A mask", ID = "GroupOperator", ParentTool = mock.nodes.g}""")
    rows = [t for t in inspect()["tools"] if t["reg_id"] == "GroupOperator"]
    assert rows[-1] == {"name": "A mask", "reg_id": "GroupOperator", "inside": "Whole"}
    assert "Whole" in [t["name"] for t in rows[:-1]]


def test_curves_are_left_out_of_the_node_list(graph):
    execute('mock.nodes.c1={Name="TitleSize",ID="BezierSpline"}; mock.nodes.c2={Name="Path1",ID="XYPath"}')
    out = inspect()
    assert out["total"] == 3 and "BezierSpline" not in json.dumps(out) and "XYPath" not in json.dumps(out)
    assert inspect(fusion_tool="TitleSize")["reg_id"] == "BezierSpline"   # still there by name


def test_only_getters_are_called(graph):
    """Read-only for real: every method called on the timeline, clip, composition, node or
    input is a getter, and no field of theirs is written."""
    execute("""
        mock.calls, mock.writes = {}, {}
        local seen = {}
        local function watch(obj)
          if type(obj) ~= "table" then return obj end
          if seen[obj] then return seen[obj] end
          local proxy = setmetatable({}, {
            __index = function(_, key)
              local v = obj[key]
              -- A method the mock lacks counts too: the host may well have it.
              local field = key == "Name" or key == "ID" or key == "ParentTool"
              if type(v) == "function" or (v == nil and not field) then
                mock.calls[#mock.calls + 1] = key
              end
              if type(v) ~= "function" then return v end
              return function(_, ...)
                local out = v(obj, ...)
                if key == "GetFusionCompByIndex" or key == "GetConnectedOutput" or key == "GetTool" then
                  return watch(out)
                elseif key == "GetToolList" or key == "GetInputList" or key == "GetItemListInTrack" then
                  local list = {}
                  for k, x in pairs(out) do list[k] = type(x) == "table" and watch(x) or x end
                  return list
                end
                return out
              end
            end,
            __newindex = function(_, key) mock.writes[#mock.writes + 1] = key end,
          })
          seen[obj] = proxy
          return proxy
        end
        local project = rp.project()
        local timeline = watch(project:GetCurrentTimeline())
        project.GetCurrentTimeline = function() return timeline end
    """)
    assert inspect()["ok"] and inspect(fusion_tool="Title", include_values=True)["ok"]
    calls = execute("return mock.calls")
    assert {"GetToolList", "GetInputList", "GetInput", "GetExpression"} <= set(calls)
    assert [c for c in calls if not c.startswith("Get")] == [] and execute("return #mock.writes") == 0


def test_reject_duplicate_nodes_or_inputs(graph):
    execute('mock.pins.duplicate=mock.pins[10]')
    assert not inspect(fusion_tool="Title", input="Input7")["ok"]
    execute("mock.nodes.duplicate=mock.nodes[6]")
    assert not inspect(fusion_tool="Title")["ok"]


def test_read_only_over_stdio(graph, isolated_home):
    async def session():
        async with connect(isolated_home) as (agent, _):
            result = await agent.call("inspect_fusion", index=1, fusion_tool="Title",
                                      input="Size", include_values=True, channel="bridge")
            assert result["inputs"][0]["driver"] == "static"
            assert result["inputs"][0]["value"] == 0
            state = await agent.call("get_resolve_state", include_clips=True, channel="bridge")
            assert state["current_timeline"]["clips"][1]["name"] == result["item"]

    asyncio.run(session())
