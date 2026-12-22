# tests/ui/test_attachment_strip_ui.py
# Purpose: The draft's files in the composer, on the real page: side by side in one strip, left to
#   right (right to left in a right-to-left page), never stacked; a picture as its thumbnail (the PNG
#   Haskap's confined reader made of it, from GET /api/attachments/<id>/picture with the session), any other file as a
#   card whose long name is cut short; its Remove at the card's inline end. A file that is not a
#   picture has no picture to fetch. A picture still being read is its tile with Haskap's two turning
#   rings, no words; another file still uploading or being read has the small rings beside its
#   words. Screenshots with HASKAP_TEST_SHOTS (its "attachment-strip" folder).
# Used by: pytest browser runs, one file at a time (the journey world's real UI on its stand-ins).

from __future__ import annotations

import base64
import struct
import zlib

import pytest

from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.shots import shots_folder

SHOTS = shots_folder("attachment-strip")
pytestmark = [pytest.mark.browser, pytest.mark.skipif(not CAN or CHROME is None, reason=WHY)]


# Returns: A small PNG, 40 by 30 pixels of one colour.
def _png() -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\xd0\x60\x40" * 40 for _ in range(30))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 40, 30, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


ATTACH = """
const png = Uint8Array.from(atob(%r), c => c.charCodeAt(0));
await addFiles([new File([png], 'Screenshot_20261221_172430.png', {type: 'image/png'}),
  new File(['Pages: 7 items, 3 per page.'], 'notes.txt', {type: 'text/plain'}),
  new File(['A long file whose name does not fit on its card.'], 'a-very-long-file-name-that-does-not-fit-on-one-card.txt', {type: 'text/plain'})]);
await until(() => { const r = [...document.querySelectorAll('#files [data-part=attachment]')];
  return r.length === 3 && r.every(x => !['uploading', 'processing'].includes(x.dataset.state)); }, 60000);
await until(() => { const i = document.querySelector('#files [data-part=attachment-thumb]'); return i && i.complete && i.naturalWidth ? i : null; }, 20000);
return 1"""

LAYOUT = """
const cards = [...document.querySelectorAll('#files [data-part=attachment]')];
const box = c => c.getBoundingClientRect();
const img = document.querySelector('#files [data-part=attachment-thumb]');
const long = cards[2].querySelector('.fname');
const rm = c => { const b = c.querySelector(':scope > .icon').getBoundingClientRect(), r = box(c);
  return Math.abs(b.right - r.right) < Math.abs(b.left - r.left) ? 'right' : 'left'; };
return {tops: cards.map(c => Math.round(box(c).top)), lefts: cards.map(c => Math.round(box(c).left)),
  pic: cards[0].classList.contains('pic'), natural: img ? [img.naturalWidth, img.naturalHeight] : null,
  alt: img ? img.alt : '', cut: long.scrollWidth > long.clientWidth, remove: cards.map(rm),
  strip: getComputedStyle(document.querySelector('#files .file-strip')).flexDirection}"""


def test_files_sit_side_by_side_with_a_picture_as_its_thumbnail(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js("await until(() => document.getElementById('input'), 30000); return 1")
        page.js(ATTACH % base64.b64encode(_png()).decode())
        got = page.js(LAYOUT)
        assert got["strip"] == "row", got
        # One row, left to right, not stacked.
        assert len(set(got["tops"])) == 1 and got["lefts"] == sorted(got["lefts"]), got
        assert got["pic"] and got["natural"] == [40, 30] and got["alt"] == "Screenshot_20261221_172430.png", got
        assert got["cut"] and got["remove"] == ["right"] * 3, got
        if SHOTS.name:
            page.shot(SHOTS / "strip-1280.png")
        # A file that is not a picture has no picture to fetch.
        text_id = page.js("return document.querySelectorAll('#files [data-part=attachment]')[1].id.slice(5)")
        assert page.js(f"return (await apiRaw('/api/attachments/{text_id}/picture')).status") == 404
        # Right to left: the same strip from the right, each Remove at the card's inline end.
        page.js("document.documentElement.dir = 'rtl'; return 1")
        rtl = page.js(LAYOUT)
        assert len(set(rtl["tops"])) == 1 and rtl["lefts"] == sorted(rtl["lefts"], reverse=True), rtl
        assert rtl["remove"] == ["left"] * 3, rtl
        assert page.errors == [], page.errors
    finally:
        page.close()


# The draft's three files held where drawFiles finds them: a picture and a text file still being
# read, and a file still uploading (no record yet).
BUSY = """
const where = whereNow();
fileRecs.set('att-pic', {id: 'att-pic', name: 'photo.png', kind: 'image', state: 'processing'});
fileRecs.set('att-txt', {id: 'att-txt', name: 'notes.txt', kind: 'text', state: 'processing'});
fileRecs.delete('att-up');
setDraftFiles(where, ['att-pic', 'att-txt', 'att-up'], []); drawFiles();
const cards = [...document.querySelectorAll('#files [data-part=attachment]')];
const rings = c => c.querySelectorAll('.ui-arc-a, .ui-arc-b').length;
const wait = cards[0].querySelector('[data-part=attachment-reading]');
const spin = wait && getComputedStyle(wait.querySelector('.ui-arc-a')).animationName;
return {pic: cards[0].classList.contains('pic'), picText: cards[0].innerText.trim().replace('✕', '').trim(),
  picRings: rings(cards[0]), role: wait && wait.getAttribute('role'), label: wait && wait.getAttribute('aria-label'),
  spin, size: wait && Math.round(wait.querySelector('.ui-arc-a').getBoundingClientRect().width),
  txt: [cards[1].querySelector('.fstate').innerText, rings(cards[1])],
  up: [cards[2].querySelector('.fstate').innerText, rings(cards[2])],
  removes: cards.map(c => !!c.querySelector(':scope > .icon'))}"""


def test_a_picture_being_read_shows_the_turning_rings_not_words(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js("await until(() => document.getElementById('input'), 30000); return 1")
        got = page.js(BUSY)
        # The picture's tile: Haskap's two turning rings, no words on it, its name and "Reading…" said
        # to a screen reader; its Remove still there.
        assert got["pic"] and got["picText"] == "" and got["picRings"] == 2, got
        assert got["role"] == "status" and got["label"] == "photo.png · Reading…", got
        assert got["spin"] == "ui-arc-spin" and got["size"] == 34, got
        # Any other file keeps its words, with the small rings beside them.
        assert got["txt"] == ["Reading…", 2] and got["up"] == ["Uploading…", 2], got
        assert got["removes"] == [True] * 3, got
        if SHOTS.name:
            page.shot(SHOTS / "reading-1280.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
