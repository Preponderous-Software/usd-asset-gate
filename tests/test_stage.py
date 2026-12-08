"""Stage helpers: native stderr capture, error text, path handling and usda scanning."""

from __future__ import annotations

import os
import types

import pytest

from usd_asset_gate import stage as stage_module
from usd_asset_gate.stage import (
    AssetContext,
    capture_native_stderr,
    normalize_diagnostic,
    open_stage,
    read_usda_text,
    tf_error_messages,
    usda_prim_line,
)


def test_capture_native_stderr_collects_non_blank_lines_on_exit():
    sink = ["earlier"]
    before = os.fstat(2).st_ino
    with capture_native_stderr(sink):
        os.write(2, b"line one\n\n   \nline two\n")
        assert sink == ["earlier"]  # appended only when the block exits
    assert sink == ["earlier", "line one", "line two"]
    assert os.fstat(2).st_ino == before  # fd 2 restored


def test_capture_native_stderr_restores_fd_when_the_block_raises():
    sink: list[str] = []
    before = os.fstat(2).st_ino
    with pytest.raises(RuntimeError):
        with capture_native_stderr(sink):
            os.write(2, b"before the error\n")
            raise RuntimeError("boom")
    assert sink == ["before the error"]
    assert os.fstat(2).st_ino == before


def test_tf_error_messages_fall_back_to_the_whole_text():
    exc = Exception("  not a Tf error\n\tsecond  line \n")
    assert tf_error_messages(exc) == ["not a Tf error second  line"]


def test_relativize_strips_the_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ctx = AssetContext(path="a.usda", abs_path=os.path.join(os.getcwd(), "a.usda"))
    cwd = os.getcwd()
    assert ctx.relativize(f"Failed to open @{cwd}{os.sep}sub{os.sep}a.usda@") == (
        f"Failed to open @sub{os.sep}a.usda@"
    )
    assert ctx.relativize("@/elsewhere/a.usda@") == "@/elsewhere/a.usda@"


def test_open_stage_success_sets_the_stage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ok.usda").write_text('#usda 1.0\n\ndef Xform "Root"\n{\n}\n', encoding="utf-8")
    ctx = AssetContext(path="ok.usda", abs_path=str(tmp_path / "ok.usda"))
    assert open_stage(ctx) == []
    assert ctx.stage is not None
    assert ctx.stage.GetPrimAtPath("/Root").IsValid()


def test_open_stage_failure_leaves_no_stage_and_relative_messages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "broken.usda").write_text('#usda 1.0\n\ndef "Root"\n{\n', encoding="utf-8")
    ctx = AssetContext(path="broken.usda", abs_path=str(tmp_path / "broken.usda"))
    messages = open_stage(ctx)
    assert messages
    assert ctx.stage is None
    cwd = os.getcwd() + os.sep
    assert not any(cwd in m for m in messages)


def test_read_usda_text_only_reads_text_layers(tmp_path):
    usda = tmp_path / "a.usda"
    usda.write_bytes(b'#usda 1.0\ndef "A"\n{\n}\n')
    assert read_usda_text(str(usda)) == '#usda 1.0\ndef "A"\n{\n}\n'

    usdc = tmp_path / "b.usda"  # binary crate content behind a text extension
    usdc.write_bytes(b"PXR-USDC" + b"\0" * 16)
    assert read_usda_text(str(usdc)) is None

    assert read_usda_text(str(tmp_path / "missing.usda")) is None


def test_read_usda_text_replaces_invalid_utf8(tmp_path):
    usda = tmp_path / "a.usda"
    usda.write_bytes(b"#usda 1.0\n# caf\xe9\n")
    assert read_usda_text(str(usda)) == "#usda 1.0\n# caf�\n"


TRICKY = '''#usda 1.0
(
    doc = """def "Fake" {
"""
)

# def "Commented"
def Xform "Root" (
    customData = {
        string note = "}{"
    }
)
{
    string label = "def \\"Nope\\" {"
    asset tex = @./weird{.png@
    def "Child"
    {
    }
}
'''


def test_usda_prim_line_ignores_comments_strings_metadata_and_asset_paths():
    assert usda_prim_line(TRICKY, "/Root") == 8
    assert usda_prim_line(TRICKY, "/Root/Child") == 16
    assert usda_prim_line(TRICKY, "/Fake") is None
    assert usda_prim_line(TRICKY, "/Commented") is None
    assert usda_prim_line(TRICKY, "/Root/Nope") is None


def test_capture_native_stderr_runs_uncaptured_when_fd_2_cannot_be_duplicated(monkeypatch):
    def no_dup(fd):
        raise OSError("no usable fd 2")

    # Only the module's own ``os`` reference is replaced, so pytest's capture is untouched.
    monkeypatch.setattr(stage_module, "os", types.SimpleNamespace(dup=no_dup))
    sink = ["earlier"]
    ran = []
    with capture_native_stderr(sink):
        ran.append(True)
    assert ran == [True]  # the block still runs
    assert sink == ["earlier"]  # and nothing is captured


def test_tf_error_messages_join_the_lines_of_one_error_and_keep_inner_quotes():
    exc = Exception(
        "\n\tError in 'Open' at line 5 in file layer.cpp : 'It's broken\n   on two lines  '\n"
    )
    assert tf_error_messages(exc) == ["It's broken on two lines"]


def test_normalize_diagnostic_drops_every_address_and_nothing_else():
    assert normalize_diagnostic("stage @a.usda@ <0x1f> and @b.usda@ <0xAbC9>)") == (
        "stage @a.usda@ and @b.usda@)"
    )
    # Not a hex address, or not preceded by a space: left alone.
    assert normalize_diagnostic("value <0xZZ> kept") == "value <0xZZ> kept"
    assert normalize_diagnostic("joined<0x1f>") == "joined<0x1f>"
    assert normalize_diagnostic("no address here") == "no address here"


def test_stats_are_computed_once_and_cached(monkeypatch):
    from pxr import Usd, UsdUtils

    stage = Usd.Stage.CreateInMemory()
    stage.DefinePrim("/Root", "Xform")
    stage.DefinePrim("/Root/Looks", "Scope")
    calls = []
    real = UsdUtils.ComputeUsdStageStats

    def counting(s):
        calls.append(s)
        return real(s)

    monkeypatch.setattr(UsdUtils, "ComputeUsdStageStats", counting)
    ctx = AssetContext(path="mem.usda", abs_path="mem.usda", stage=stage)
    first = ctx.stats
    assert ctx.stats is first
    assert len(calls) == 1
    assert first["totalPrimCount"] == 2
    assert first["primary"]["primCountsByType"]["Xform"] == 1


def test_asset_contexts_do_not_share_diagnostics():
    a = AssetContext(path="a.usda", abs_path="a.usda")
    b = AssetContext(path="b.usda", abs_path="b.usda")
    a.diagnostics.append("warning")
    assert b.diagnostics == []
    assert a.stage is None


def test_read_usda_text_short_empty_and_directory_paths(tmp_path):
    short = tmp_path / "short.usda"
    short.write_bytes(b"#usda")  # shorter than the 8-byte header read
    assert read_usda_text(str(short)) == "#usda"

    empty = tmp_path / "empty.usda"
    empty.write_bytes(b"")
    assert read_usda_text(str(empty)) is None

    assert read_usda_text(str(tmp_path)) is None  # a directory: OSError is swallowed


def test_usda_prim_line_returns_none_when_the_parent_has_no_body():
    text = '#usda 1.0\n\ndef "A"\n'
    assert usda_prim_line(text, "/A") == 3
    assert usda_prim_line(text, "/A/B") is None


def test_usda_prim_line_stops_at_an_unterminated_triple_quoted_string():
    text = (
        "#usda 1.0\n"
        'def "A"\n'
        "{\n"
        '    string doc = """never closed\n'
        '    def "B"\n'
        "    {\n"
        "    }\n"
        "}\n"
    )
    assert usda_prim_line(text, "/A") == 2
    assert usda_prim_line(text, "/A/B") is None  # "B" is inside the string


def test_usda_prim_line_reads_the_name_past_type_and_inline_metadata():
    text = (
        "#usda 1.0\n"
        'def Xform "Root" (kind = "component")\n'
        "{\n"
        '    def Mesh "Body" (prepend apiSchemas = ["MaterialBindingAPI"])\n'
        "    {\n"
        "    }\n"
        "}\n"
    )
    assert usda_prim_line(text, "/Root") == 2
    assert usda_prim_line(text, "/Root/Body") == 4
    assert usda_prim_line(text, "/Root/Body.points") == 4
