# tests/runtime/test_anchored.py
# Purpose: Checks the link-safe file operations inside a tree that agent code can change
#   (harness.runtime.anchored, and on Windows harness.runtime.windows_anchored) on every
#   platform: files written (parents made, rewritten shorter, bytes kept exactly), read, removed
#   and folders made inside the tree; a linked folder on the way (a symlink, on Windows a
#   junction) never followed, the victim it points to untouched, with UnsafePath (ELOOP); a link
#   at the last entry refused for reading and writing and removed itself, never its target; a
#   folder where a file belongs, a file where a folder belongs and paths leaving the tree
#   refused. A folder held is the one written: elsewhere a held folder renamed still takes the
#   write; on Windows it cannot be renamed while held. On Windows also: a name with a backslash
#   or a colon refused, a folder Windows places anywhere but in the one held refused, a file
#   made without its write bit read-only and still removable.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import errno
import os
import sys

import pytest

from harness.runtime import anchored

WINDOWS = sys.platform == "win32"


# Makes ``at`` a link to the folder ``target``: a junction on Windows (no privilege needed), a
#   symlink elsewhere.
def _link_folder(target, at) -> None:
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        os.symlink(target, at)


# Makes ``at`` a symlink to the file ``target``; skips the test on a Windows PC that may not make
#   one (no Developer Mode, not an administrator).
def _link_file(target, at) -> None:
    try:
        os.symlink(target, at)
    except OSError as exc:
        if WINDOWS and getattr(exc, "winerror", None) == 1314:
            pytest.skip("this Windows user may not make symbolic links (no Developer Mode)")
        raise


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim.txt").write_bytes(b"the person's own\n")
    return root, outside


def test_files_are_written_read_and_removed_inside_the_tree(tree):
    root, _ = tree
    anchored.write_bytes(root, "a/b/c.txt", b"one\r\ntwo\n\x1a three\n")
    assert (root / "a" / "b" / "c.txt").read_bytes() == b"one\r\ntwo\n\x1a three\n"
    assert anchored.read_bytes(root, "a/b/c.txt") == b"one\r\ntwo\n\x1a three\n"
    anchored.write_bytes(root, "a/b/c.txt", b"x")
    assert anchored.read_bytes(root, "a/b/c.txt") == b"x"
    assert anchored.read_bytes(root, "a/missing.txt") is None
    assert anchored.read_bytes(root, "nowhere/missing.txt") is None
    assert anchored.read_bytes(root.parent / "no-root", "a.txt") is None
    anchored.unlink(root, "a/b/c.txt")
    assert not (root / "a" / "b" / "c.txt").exists()
    anchored.unlink(root, "a/b/c.txt")
    anchored.unlink(root, "nowhere/c.txt")
    top = anchored.open_anchor(root)
    try:
        made = anchored.descend(top, "made", create=True)
        os.close(made)
        again = anchored.descend(top, "made", create=True)
        os.close(again)
        assert (root / "made").is_dir()
        with pytest.raises(FileNotFoundError):
            anchored.descend(top, "absent")
    finally:
        os.close(top)


def test_a_linked_folder_on_the_way_is_never_followed(tree):
    root, outside = tree
    _link_folder(outside, root / "link")
    for act in (lambda: anchored.read_bytes(root, "link/victim.txt"),
                lambda: anchored.write_bytes(root, "link/victim.txt", b"overwritten"),
                lambda: anchored.write_bytes(root, "link/new/file.txt", b"planted"),
                lambda: anchored.unlink(root, "link/victim.txt"),
                lambda: anchored.open_anchor(root / "link")):
        with pytest.raises(anchored.UnsafePath) as caught:
            act()
        assert caught.value.errno == errno.ELOOP
    top = anchored.open_anchor(root)
    try:
        with pytest.raises(anchored.UnsafePath) as caught:
            anchored.descend(top, "link", create=True)
        assert caught.value.errno == errno.ELOOP
    finally:
        os.close(top)
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"
    assert sorted(p.name for p in outside.iterdir()) == ["victim.txt"]


def test_a_linked_folder_as_the_last_entry_is_refused_and_removed_itself(tree):
    root, outside = tree
    _link_folder(outside, root / "link")
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.read_bytes(root, "link")
    assert caught.value.errno == errno.ELOOP
    anchored.unlink(root, "link")
    assert not os.path.lexists(root / "link")
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"


def test_a_linked_file_is_refused_and_removed_itself(tree):
    root, outside = tree
    _link_file(outside / "victim.txt", root / "link.txt")
    for act in (lambda: anchored.read_bytes(root, "link.txt"),
                lambda: anchored.write_bytes(root, "link.txt", b"overwritten")):
        with pytest.raises(anchored.UnsafePath) as caught:
            act()
        assert caught.value.errno == errno.ELOOP
    anchored.unlink(root, "link.txt")
    assert not os.path.lexists(root / "link.txt")
    assert (outside / "victim.txt").read_bytes() == b"the person's own\n"


def test_the_wrong_kind_of_entry_and_paths_out_of_the_tree_are_refused(tree):
    root, _ = tree
    (root / "folder").mkdir()
    (root / "file.txt").write_bytes(b"f")
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.read_bytes(root, "folder")
    assert caught.value.errno == errno.EINVAL
    with pytest.raises(IsADirectoryError):
        anchored.write_bytes(root, "folder", b"x")
    with pytest.raises(OSError) as caught:
        anchored.unlink(root, "folder")
    assert caught.value.errno in (errno.EISDIR, errno.EPERM)
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.write_bytes(root, "file.txt/inner.txt", b"x")
    assert caught.value.errno == errno.ENOTDIR
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.open_anchor(root / "file.txt")
    assert caught.value.errno == errno.ENOTDIR
    for rel in ("../outside/victim.txt", "a/../../x", "/etc/passwd", "", "."):
        with pytest.raises(anchored.UnsafePath) as caught:
            anchored.write_bytes(root, rel, b"x")
        assert caught.value.errno == errno.EINVAL
    assert (root / "folder").is_dir() and (root / "file.txt").read_bytes() == b"f"


@pytest.mark.skipif(WINDOWS, reason="a held folder cannot be renamed on Windows (next test)")
def test_a_held_folder_renamed_still_takes_the_write(tree):
    root, _ = tree
    (root / "a").mkdir()
    with anchored.parent_of(root, "a/file.txt") as (d, name):
        os.rename(root / "a", root / "moved")
        (root / "a").mkdir()
        fd = os.open(name, os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=d)
        os.close(fd)
    assert (root / "moved" / "file.txt").exists() and not (root / "a" / "file.txt").exists()


@pytest.mark.skipif(not WINDOWS, reason="Windows' sharing modes")
def test_a_held_folder_cannot_be_renamed_or_deleted_on_windows(tree, tmp_path):
    root, _ = tree
    (root / "a" / "b").mkdir(parents=True)
    with anchored.parent_of(root, "a/b/file.txt") as (_d, _name):
        for held in (root, root / "a", root / "a" / "b"):
            with pytest.raises(PermissionError):
                os.rename(held, tmp_path / "moved")
        with pytest.raises(PermissionError):
            os.rmdir(root / "a" / "b")
    os.rename(root / "a", root / "free")
    assert (root / "free" / "b").is_dir()


@pytest.mark.skipif(not WINDOWS, reason="Windows names")
def test_a_name_with_a_backslash_or_a_colon_is_refused_on_windows(tree):
    from harness.runtime import windows_anchored

    root, _ = tree
    (root / "a").mkdir()
    for rel in ("a\\..\\..\\outside\\victim.txt", "a\\b.txt", "file.txt:stream", "C:x"):
        with pytest.raises(anchored.UnsafePath) as caught:
            anchored.write_bytes(root, rel, b"x")
        assert caught.value.errno == errno.EINVAL
    top = anchored.open_anchor(root)
    try:
        with pytest.raises(OSError) as caught:
            windows_anchored.open_dir("a\\..", dir_fd=top)
        assert caught.value.errno == errno.EINVAL
    finally:
        os.close(top)
    assert sorted(p.name for p in root.iterdir()) == ["a"]


@pytest.mark.skipif(not WINDOWS, reason="Windows' own path of a handle")
def test_a_folder_windows_places_elsewhere_is_refused(tree, monkeypatch):
    from harness.runtime import windows_anchored

    root, _ = tree
    (root / "a").mkdir()
    real = windows_anchored._final
    monkeypatch.setattr(windows_anchored, "_final",
                        lambda handle, name: ("\\Device\\Elsewhere\\a" if name == "a"
                                              else real(handle, name)))
    with pytest.raises(anchored.UnsafePath) as caught:
        anchored.write_bytes(root, "a/file.txt", b"x")
    assert caught.value.errno == errno.ELOOP
    assert not (root / "a" / "file.txt").exists()


@pytest.mark.skipif(not WINDOWS, reason="Windows' read-only attribute")
def test_a_file_made_without_its_write_bit_is_read_only_and_still_removed(tree):
    root, _ = tree
    anchored.write_bytes(root, "ro.txt", b"r", mode=0o444)
    assert os.stat(root / "ro.txt").st_file_attributes & 0x1
    assert anchored.read_bytes(root, "ro.txt") == b"r"
    anchored.unlink(root, "ro.txt")
    assert not (root / "ro.txt").exists()
