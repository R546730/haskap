# tests/entries/test_pandoc_adapter.py
# Purpose: Checks the pandoc adapter's launch for the cases its PDF scratch and read-only working
#   copy used to break: a relative --extract-media lands in the collected outputs folder (the
#   convert run starts there, so the media sits beside the converted document as a relative
#   link), and the file a pandoc: line names relative (a Lua filter, a defaults or metadata
#   file) is made absolute against the working copy, so pandoc finds it wherever it runs.
# Used by: pytest (scripts/run_tests.py collects it). The prepare path needs no pandoc installed
#   (scanner.program is stubbed); the jailed run is skipped where pandoc or a sandbox is missing.

from __future__ import annotations

import importlib.util

import pytest

from harness.entries import registry
from harness.entries.contract import RunContext


def _runner():
    e = registry.get("pandoc")
    if e is None:
        pytest.skip("pandoc is not listed in this checkout")
    path = e.adapter_dir / "runner.py"
    spec = importlib.util.spec_from_file_location("haskap_test_pandoc_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_relative_file_options_are_made_absolute_against_the_working_copy(tmp_path):
    r = _runner()
    root = tmp_path / "wc"
    root.mkdir()
    (root / "f.lua").write_text("return {}\n")
    (root / "meta.yaml").write_text("title: X\n")
    (root / "d.yaml").write_text("to: html5\n")
    got = r.resolve_file_options(
        ["--lua-filter", "f.lua", "--metadata-file=meta.yaml", "-d", "d.yaml",
         "--css", "style.css", "--toc"], root)
    assert got == ["--lua-filter", str(root / "f.lua"),
                   f"--metadata-file={root / 'meta.yaml'}", "-d", str(root / "d.yaml"),
                   # --css goes through the resource path, and an absent file, left unchanged.
                   "--css", "style.css", "--toc"]
    # An already-absolute path, and a file that is not in the working copy, are left as given.
    outside = tmp_path / "elsewhere.lua"
    outside.write_text("return {}\n")
    assert r.resolve_file_options(["--lua-filter", str(outside)], root) == [
        "--lua-filter", str(outside)]
    assert r.resolve_file_options(["--lua-filter", "missing.lua"], root) == [
        "--lua-filter", "missing.lua"]


def test_extracts_media_is_recognised_in_either_form():
    r = _runner()
    assert r.extracts_media(["--extract-media=media"])
    assert r.extracts_media(["--extract-media", "media"])
    assert not r.extracts_media(["--toc", "--embed-resources"])


def _prepare(mod, tmp_path, task_text, workspace_files):
    e = registry.get("pandoc")
    point = next(p for p in e.manifest.entry_points if p.id == "convert")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    for name, body in workspace_files.items():
        (ws / name).write_text(body)
    task = tmp_path / "task.md"
    task.write_text(task_text)
    ctx = RunContext(entry=e, entry_point=point, install_dir=tmp_path / "inst", workspace=ws,
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"task": task}, connection="", model="", proxy_port=0,
                     proxy_token="")
    from unittest import mock

    from adapters._shared import scanner

    with mock.patch.object(scanner, "program", lambda c: "/x/pandoc"):
        return mod.RUNNER.prepare(ctx)


def test_a_convert_that_extracts_media_starts_in_the_collected_outputs_folder(tmp_path):
    mod = _runner()
    plan = _prepare(mod, tmp_path, "to: gfm\nfile: in.md\npandoc: --extract-media=media\n",
                    {"in.md": "# Hi\n"})
    # It starts in converted/ (writable, collected), so media/ lands beside the document.
    assert plan.chdir == (tmp_path / "out" / "converted")
    # Without --extract-media, it starts in the working copy, as before.
    plan2 = _prepare(mod, tmp_path, "to: gfm\nfile: in.md\n", {"in.md": "# Hi\n"})
    assert plan2.chdir == (tmp_path / "ws")


def test_a_pdf_runs_in_scratch_with_its_relative_lua_filter_made_absolute(tmp_path):
    mod = _runner()
    plan = _prepare(mod, tmp_path, "to: pdf\nfile: in.md\npandoc: --lua-filter f.lua\n",
                    {"in.md": "# Hi\n", "f.lua": "return {}\n"})
    assert plan.chdir == (tmp_path / "s")
    assert str(tmp_path / "ws" / "f.lua") in plan.argv


# A 1x1 PNG as a data: URI, so a self-contained Markdown source has media to extract.
_PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGM"
        "AAQAABQABDQottAAAAABJRU5ErkJggg==")


# End to end in the jail: --extract-media writes the picture into converted/, beside the
# document, which links it by a relative path, and the media is collected as an output.
def test_extract_media_lands_beside_the_document_and_is_collected(tmp_path):
    from tests.entries.test_sbom_config_doc_entries import _ready, _task, pandoc_run

    if not _ready("pandoc"):
        pytest.skip("pandoc is not installed here, or no sandbox")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "in.md").write_text(f"# Title\n\n![pic]({_PNG})\n")
    outcome, out, _asked = pandoc_run(ws, tmp_path, point_id="convert", inputs=_task(
        tmp_path, "file: in.md\nto: gfm\npandoc: --extract-media=media\n"))
    assert outcome.status == "completed", outcome.detail
    doc = (out / "converted" / "in.md").read_text()
    # The picture is linked by a relative path (media/...), not an absolute jail path.
    assert "media/" in doc and str(out) not in doc
    assert list((out / "converted" / "media").rglob("*.png")), sorted(
        p.as_posix() for p in (out / "converted").rglob("*"))
    assert any(o.name == "media" for o in outcome.outputs)
