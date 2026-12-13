"""tmk.assoc: the associative layer of reflex.tmk and memory.tmk, and its file. No engine."""
import errno
import os
import random
import shutil
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import assoc as A
from tmk import layers as L
from tmk import userfs as U

H = bytes(range(32))
H2 = bytes(range(1, 33))


def addr(text):
    return A.address_of(text.split())


def val(text):
    return {"text": text}


def ok(v):
    return isinstance(v, dict) and isinstance(v.get("text"), str)


def test_a_read_fires_only_when_every_position_matches():
    a = A.Assoc(8)
    i, surprise = a.write(addr("my editor"), (), val("vim"))
    assert (i, surprise) == (0, 1)
    assert a.read(addr("my editor")) == 0
    assert a.read(addr("editor my")) is None and a.read(addr("my editor x")) is None and a.read(addr("my")) is None
    assert a.write(addr("a b"), (), val("x"))[0] == 1                  # a new address takes the lowest free slot


def test_write_overwrites_in_place_and_surprise_is_the_prediction_error():
    a = A.Assoc(8)
    i, _ = a.write(addr("my editor"), (), val("vim"))
    a.write(addr("other"), (), val("o"))
    j, s = a.write(addr("my editor"), (), val("emacs"))
    assert (j, s) == (i, 1) and a.slots[i].value == val("emacs") and len(a.slots) == 2
    before = a.slots[i].strength
    j, s = a.write(addr("my editor"), (), val("emacs"))                # the same value again: reinforce only
    assert (j, s) == (i, 0) and a.slots[i].strength > before and len(a.slots) == 2
    a.write(addr("my editor"), (), val("emacs"), pinned=True)
    a.write(addr("my editor"), (), val("emacs"), pinned=False)
    assert a.slots[i].pinned                                           # reinforcing never unpins


def test_a_full_layer_evicts_the_weakest_unpinned_slot_and_never_a_pinned_one():
    a = A.Assoc(3)
    a.write(addr("p"), (), val("p"), pinned=True)
    a.write(addr("old"), (), val("1"))
    a.write(addr("new"), (), val("2"))
    a.reinforce(a.read(addr("old")))                                   # old is now stronger than new
    a.write(addr("third"), (), val("3"))
    assert a.read(addr("new")) is None and a.read(addr("old")) is not None and a.read(addr("p")) is not None
    for t in ("old", "third"):
        a.slots[a.read(addr(t))].pinned = True
    clock = a.clock
    with pytest.raises(A.LayerFull, match="all 3 slots are pinned"):
        a.write(addr("fourth"), (), val("4"))
    assert len(a.slots) == 3 and a.clock == clock and a.write(addr("p"), (), val("p2"))[1] == 1   # nothing lost; overwrites still work


def test_decay_drops_faded_unpinned_slots_and_keeps_pinned_ones():
    a = A.Assoc(8)
    a.write(addr("keep"), (), val("k"), pinned=True)
    a.write(addr("fade"), (), val("f"))
    a.clock += int(A.HALF_LIFE * 6)                                    # far more than log2(1 / FLOOR) half lives
    a.write(addr("now"), (), val("n"))
    assert a.read(addr("fade")) is None and a.read(addr("keep")) is not None and a.read(addr("now")) is not None


def test_rank_weights_rare_words_and_breaks_ties_by_strength_then_age():
    a = A.Assoc(8)
    for i, text in enumerate(("my editor is vim", "my shell is fish", "my editor theme is dark")):
        a.write(addr(text), A.content_of(A.content_words(text)), val(text))
    texts = lambda q: [a.slots[i].value["text"] for _, i in a.rank(A.content_of(A.content_words(q)))]
    assert texts("theme") == ["my editor theme is dark"]
    assert texts("my editor theme")[0] == "my editor theme is dark"
    assert texts("editor") == ["my editor theme is dark", "my editor is vim"]      # a tie: the newer one first
    assert texts("nothing here") == []
    a.reinforce(a.read(addr("my editor is vim")))
    assert texts("editor")[0] == "my editor is vim"                                 # a tie: the stronger one first


def _filled():
    a = A.Assoc(16)
    for t in ("my editor is vim", "naïve café: 東京 ☃", 'quote " and \\ slash'):
        a.write(addr(t), A.content_of(A.content_words(t)), val(t), pinned=t.startswith("my"))
    return a


def test_encode_decode_round_trips_and_stores_plain_utf8():
    a = _filled()
    b = a.encode()
    assert A.Assoc.decode(b, ok) == a and A.Assoc.decode(b, ok).read(addr("my editor is vim")) == 0
    assert "東京".encode() in b and "naïve café".encode() in b            # a raw scan finds a text in any script


def _payload(count=1, capacity=8, clock=10, rows=()):
    return struct.pack("<4sIQI", b"ASC1", capacity, clock, count) + b"".join(rows)


def _row(i=0, tick=5, strength=1.0, pinned=0, address=(1,), content=(), value=b'{"text":"x"}', na=None, nc=None, vl=None):
    head = struct.pack("<IQdBHHI", i, tick, strength, pinned, len(address) if na is None else na,
                       len(content) if nc is None else nc, len(value) if vl is None else vl)
    return head + struct.pack(f"<{len(address) + len(content)}Q", *address, *content) + value


@pytest.mark.parametrize("raw", [
    b"", b"ASC1", b"XXXX" + bytes(16), _payload(count=1 << 31), _payload(count=9, capacity=8), _payload(capacity=0),
    _payload(capacity=1 << 31), _payload(clock=1 << 60), _payload(count=1),                                # no rows at all
    _payload(rows=[_row(strength=float("nan"))]), _payload(rows=[_row(strength=float("inf"))]), _payload(rows=[_row(strength=-1.0)]),
    _payload(rows=[_row(strength=1e9)]), _payload(rows=[_row(tick=11)]), _payload(rows=[_row(i=8)]),
    _payload(count=2, rows=[_row(i=1), _row(i=1, address=(2,))]), _payload(count=2, rows=[_row(i=2), _row(i=1, address=(2,))]),
    _payload(count=2, rows=[_row(i=0), _row(i=1)]),                                                       # the same address twice
    _payload(rows=[_row(pinned=2)]), _payload(rows=[_row(address=())]), _payload(rows=[_row(address=(5, 3))]),
    _payload(rows=[_row(address=(3, 3))]), _payload(rows=[_row(na=60000)]), _payload(rows=[_row(nc=60000)]),
    _payload(rows=[_row(vl=1 << 31)]), _payload(rows=[_row(value=b"\xff\xfe")]), _payload(rows=[_row(value=b"[1,2]")]),
    _payload(rows=[_row(value=b'{"text":NaN}')]), _payload(rows=[_row(value=b"[" * 100000)]), _payload(rows=[_row(value=b'{"text":1}')]),
    _payload(rows=[_row()]) + b"x",
])
def test_decode_refuses_hostile_bytes_with_layererror_only(raw):
    with pytest.raises(L.LayerError):
        A.Assoc.decode(raw, ok)


def test_decode_accepts_the_well_formed_minimum():
    a = A.Assoc.decode(_payload(rows=[_row()]), ok)
    assert a.slots[0].value == val("x") and a.read((1,)) == 0


def test_decode_survives_random_byte_flips_and_truncations():
    good = _filled().encode()
    rng = random.Random(20261213)
    survived = 0
    for n in range(600):
        b = bytearray(good)
        if n % 3 == 0:
            b = b[:rng.randrange(len(b))]
        else:
            for _ in range(rng.randrange(1, 4)):
                b[rng.randrange(len(b))] = rng.randrange(256)
        try:
            a = A.Assoc.decode(bytes(b), ok)
        except L.LayerError:
            continue
        survived += 1
        assert len(a.slots) <= a.capacity and all(ok(s.value) for s in a.slots.values())   # a flip in a text is still a valid layer
    assert survived < 600


# ------------------------------------------------------------------ the file
def _lf(tmp_path, abi=H, capacity=16, name="t.tmk"):
    st = U.StateDir(str(tmp_path / "s"))
    return st, A.LayerFile(st, name, L.LayerType.MEMORY, abi, capacity, ok, lambda v: [v["text"]])


def _again(st):
    """A new session's file object over the same state dir."""
    return A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok, lambda v: [v["text"]])


def test_nothing_is_written_until_something_is_learned_and_an_unchanged_layer_is_not_rewritten(tmp_path):
    _, f = _lf(tmp_path)
    a, abi, note = f.load()
    assert (len(a.slots), abi, note) == (0, None, "") and not f.save(a) and not os.path.exists(f.path)
    a.write(addr("x"), (), val("1"))
    assert f.save(a) and not f.save(a)
    assert os.stat(f.path).st_mode & 0o777 == 0o600 and L.read_layer(f.path, L.LayerType.MEMORY).base_abi_hash == H
    a2, abi, note = f.load()
    assert a2 == a and abi == H and note == ""


def test_the_previous_generation_becomes_a_private_slot_once_per_session(tmp_path):
    st, f = _lf(tmp_path)
    a, _, _ = f.load()
    for n in range(3):
        a.write(addr("x"), (), val(str(n)))
        f.save(a)
    assert st.slot_files("t.tmk") == []                                   # this session's own saves are not rollback points
    f2 = A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok)          # a new session
    b, _, _ = f2.load()
    for n in range(3, 6):
        b.write(addr("x"), (), val(str(n)))
        f2.save(b)
    assert len(st.slot_files("t.tmk")) == 1                               # one slot per session, not one per save
    assert A.Assoc.decode(L.read_layer(st.slot_files("t.tmk")[0]).payload, ok).slots[0].value == val("2")
    f3 = A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok)
    c, _, _ = f3.load()
    c.write(addr("x"), (), val("6"))
    f3.save(c)
    assert len(st.slot_files("t.tmk")) == 2
    assert all(os.stat(s).st_mode & 0o777 == 0o600 for s in st.slot_files("t.tmk"))


def _two_generations(tmp_path):
    st, f = _lf(tmp_path)
    a, _, _ = f.load()
    a.write(addr("x"), (), val("gen1"))
    f.save(a)
    f2 = A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok)
    b, _, _ = f2.load()
    b.write(addr("x"), (), val("gen2"))
    f2.save(b)
    return st, f, a


@pytest.mark.parametrize("damage", ["garbage", "truncated", "wrong_type", "bad_payload"])
def test_a_bad_file_is_quarantined_and_the_newest_valid_slot_comes_back(tmp_path, damage):
    st, f, gen1 = _two_generations(tmp_path)
    data = Path(f.path).read_bytes()
    bad = {"garbage": b"TMK2junk", "truncated": data[:70], "wrong_type": L.encode_layer(L.LayerType.REFLEX, b"", H),
           "bad_payload": L.encode_layer(L.LayerType.MEMORY, b"not a layer", H)}[damage]
    Path(f.path).write_bytes(bad)
    a, abi, note = A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok).load()
    assert a == gen1 and abi == H and "t.tmk rejected" in note and "restored rollback slot t.tmk.1" in note
    copies = [n for n in os.listdir(st.path) if ".corrupt-" in n]
    assert len(copies) == 1 and Path(os.path.join(st.path, copies[0])).read_bytes() == bad
    assert L.read_layer(f.path, L.LayerType.MEMORY) and os.stat(f.path).st_mode & 0o777 == 0o600   # the slot is the file again
    assert A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok).load()[2] == ""


def test_with_every_slot_bad_the_layer_starts_empty_and_says_so(tmp_path):
    st, f, _ = _two_generations(tmp_path)
    for s in st.slot_files("t.tmk") + [f.path]:
        Path(s).write_bytes(b"garbage")
    a, abi, note = A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok).load()
    assert len(a.slots) == 0 and abi is None and "starting empty" in note


def test_a_full_disk_leaves_the_previous_file_valid_and_the_layer_usable(tmp_path, monkeypatch):
    st, f = _lf(tmp_path)
    a, _, _ = f.load()
    a.write(addr("x"), (), val("1"))
    f.save(a)
    before = Path(f.path).read_bytes()
    a.write(addr("y"), (), val("2"))

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(L.os, "fsync", full)
    with pytest.raises(OSError):
        f.save(a)
    monkeypatch.undo()
    assert Path(f.path).read_bytes() == before and not [n for n in os.listdir(st.path) if ".tmp." in n]
    assert a.read(addr("y")) is not None and f.save(a)                    # still usable, and the retry works
    assert A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok).load()[0] == a


def test_purge_leaves_no_trace_in_the_file_its_slots_or_quarantined_copies(tmp_path):
    st, f = _lf(tmp_path)
    secret = 'zebra "quoted" 東京'
    a, _, _ = f.load()
    a.write(addr("subject"), (), val("old " + secret))
    a.write(addr("other"), (), val("stays"))
    f.save(a)
    for n in range(2):                                                    # slots that hold the text, as older values of the same address
        f2 = A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok)
        b, _, _ = f2.load()
        b.write(addr("subject"), (), val(f"v{n} " + secret))
        f2.save(b)
    Path(f.path + ".corrupt-1").write_bytes(b"junk " + secret.encode() + b" junk")                 # undecodable, holds the text
    Path(f.path + ".corrupt-2").write_bytes(b"unrelated junk")                                    # undecodable: nobody can prove what is in it
    shutil.copy(f.path, f.path + ".corrupt-3")                                                    # a decodable copy
    Path(os.path.join(st.slots, "t.tmk.3")).write_bytes(b"bad slot " + b"\x00" * 9)               # an undecodable slot
    gone = f.purge(a, lambda s: s.address == addr("subject"))
    assert gone.found[0] == "old " + secret and set(gone.found) == {"old " + secret, "v0 " + secret, "v1 " + secret}   # the older values too, once each
    assert gone.damaged == 3 and a.read(addr("other")) is not None
    for root, _, files in os.walk(st.path):
        for n in files:
            raw = Path(os.path.join(root, n)).read_bytes()
            assert secret.encode() not in raw and b"zebra" not in raw, n
    assert not any(".corrupt-1" in n or ".corrupt-2" in n for n in os.listdir(st.path)) and not os.path.exists(os.path.join(st.slots, "t.tmk.3"))
    assert os.path.exists(f.path + ".corrupt-3")                                                  # a decodable copy is rewritten, not deleted
    assert A.LayerFile(st, "t.tmk", L.LayerType.MEMORY, H, 16, ok).load()[0] == a
    for s in st.slot_files("t.tmk"):                                      # the other fact survives in the slots
        assert b"stays" in Path(s).read_bytes()


def test_a_purge_that_finds_nothing_touches_nothing_not_even_a_damaged_copy(tmp_path):
    _, f = _lf(tmp_path)
    a, _, _ = f.load()
    a.write(addr("x"), (), val("1"))
    f.save(a)
    Path(f.path + ".corrupt-1").write_bytes(b"junk")
    before = os.stat(f.path).st_mtime_ns
    assert f.purge(a, lambda s: False) == A.Purged([], 0) and os.path.exists(f.path + ".corrupt-1") and os.stat(f.path).st_mtime_ns == before


def test_find_lists_the_texts_of_the_layer_and_of_every_decodable_copy_without_erasing(tmp_path):
    st, f = _lf(tmp_path)
    a, _, _ = f.load()
    a.write(addr("x"), (), val("one"))
    f.save(a)
    f2 = _again(st)
    b, _, _ = f2.load()
    b.write(addr("x"), (), val("two"))
    f2.save(b)
    Path(f.path + ".corrupt-1").write_bytes(b"one in junk")
    assert f2.find(lambda s: s.address == addr("x"), b) == ["two", "one"] and f2.find(lambda s: s.address == addr("x")) == ["one"]   # no assoc: the copies only
    assert b"one" in Path(st.slot_files("t.tmk")[0]).read_bytes() and os.path.exists(f.path + ".corrupt-1")


def test_leftover_temp_files_of_the_layer_go_at_load_and_at_purge_and_other_files_stay(tmp_path):
    st, f = _lf(tmp_path)
    a, _, _ = f.load()
    a.write(addr("x"), (), val("secret-one"))
    f.save(a)
    mine = [f.path + ".tmp.aaa", os.path.join(st.slots, "t.tmk.1.tmp.bbb")]
    other = [os.path.join(st.path, "u.tmk.tmp.ccc"), os.path.join(st.slots, "u.tmk.1.tmp.ddd"), os.path.join(st.path, "t.tmkx.tmp.eee")]
    for p in [*mine, *other]:
        Path(p).write_bytes(b"secret-one")
    f.load()
    assert not any(os.path.exists(p) for p in mine) and all(os.path.exists(p) for p in other)
    Path(mine[0]).write_bytes(b"secret-one")
    f.purge(a, lambda s: True)
    assert not os.path.exists(mine[0])


def test_a_purge_that_fails_part_way_changes_nothing_in_memory_and_a_retry_finishes_it(tmp_path, monkeypatch):
    for fail_at in range(1, 5):
        root = tmp_path / str(fail_at)
        st, f = _lf(root)
        a, _, _ = f.load()
        a.write(addr("subject"), (), val("zebra one"))
        a.write(addr("other"), (), val("stays"))
        f.save(a)
        for n in range(2):                                                # two slots hold the text
            f2 = _again(st)
            b, _, _ = f2.load()
            b.write(addr("subject"), (), val(f"zebra v{n}"))
            f2.save(b)
        a = f2.load()[0]
        Path(f.path + ".corrupt-3").write_bytes(Path(f.path).read_bytes())          # a decodable quarantined copy
        calls, real = [], A.atomic_write

        def flaky(path, data, mode=None, calls=calls, real=real, fail_at=fail_at):
            calls.append(path)
            if len(calls) == fail_at:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(path, data, mode)
        monkeypatch.setattr(A, "atomic_write", flaky)
        with pytest.raises(OSError):
            f2.purge(a, lambda s: s.address == addr("subject"))
        assert a.read(addr("subject")) is not None and a.read(addr("other")) is not None            # memory is changed last
        assert _again(st).load()[0].read(addr("other")) is not None   # nothing else was lost
        monkeypatch.setattr(A, "atomic_write", real)
        assert f2.purge(a, lambda s: s.address == addr("subject")).found and a.read(addr("subject")) is None
        for d, _, names in os.walk(st.path):
            for n in names:
                assert b"zebra" not in Path(d, n).read_bytes(), (fail_at, n)


def test_growth_is_bounded_by_the_capacity_and_the_file_size(tmp_path):
    _, f = _lf(tmp_path, capacity=64)
    a, _, _ = f.load()
    for n in range(3000):
        t = f"fact number {n} about topic {n % 97}"
        a.write(addr(t), A.content_of(A.content_words(t)), val(t), pinned=n % 50 == 0)
        a.write(addr(f"subject {n % 40}"), (), val(f"value {n}"))        # overwrites
        assert len(a.slots) <= 64
    f.save(a)
    assert len(a.slots) <= 64 and os.path.getsize(f.path) < 64 * 400
    assert sum(1 for s in a.slots.values() if s.pinned) > 0


@pytest.mark.parametrize("text, want", [
    ('Is "C++" ok? (x is -5.)', ["is", "c++", "ok", "x", "is", "-5"]), ("my folder is /src:", ["my", "folder", "is", "/src"]),
    ("See .bashrc, don't", ["see", ".bashrc", "don't"]), ("cd ..", ["cd", ".."]), ("echo a > b", ["echo", "a", ">", "b"]), ("  ", []),
])
def test_tokens_keep_what_makes_two_things_different(text, want):
    assert A.tokens(text) == want
    assert A.tokens("c") != A.tokens("c++") and A.tokens("x is 5") != A.tokens("x is -5") and A.tokens("/src") != A.tokens("src")


@pytest.mark.parametrize("haystack, text, yes", [
    ("I have a dog", "a", False), ("I have a dog", "have a dog", True), ("show a.txt", "a", False), ("show a.txt", "A.TXT.", True), ("my editor is vim", "editor is", True),
    ("my editor is vim", "is editor", False), ("my editor is vim", "", False), ("my editor is vim", "  ?", False),
    ("zebra-vim", "zebra", False), ("ls zebra files", "zebra", True), ("", "x", False),
    ("the color of the car is red", "color of car is", True), ("color of car is red", "the color of the car is", True),
    ("an apple a day", "apple day", True), ("the", "the", False),
])
def test_mentions_is_a_contiguous_run_of_tokens_not_a_substring(haystack, text, yes):
    assert A.mentions(haystack, text) is yes


@pytest.mark.parametrize("text", [
    "my password for github is x", "token for the api = x", "the passwd is x", "my token for github: x", "password of the vpn is x",
    "my password for the home wifi is x", "my passwords are x", "my bank PIN is x", "the secret key is x", "my wifi password was x",
    "my pin code is 1234", "the passcode is 0000", "my private key is abc", "the secrets were abc", "my api keys are abc", "Token: abc",
    "my secret = abc", "the PIN: 1234", "my passphrases were abc", "the password of the router in the hall is abc",
    "token for the api key rotation is monthly",
])
def test_more_secret_shapes_are_caught(text):
    assert A.looks_like_secret(text)


@pytest.mark.parametrize("text", [
    "my token budget is 35M", "my password manager is bitwarden", "my pinned ui is dice", "my password policy is strict", "the token limit is 8k",
    "the secret store is vault", "my pin count is 3", "the api key usage is low", "the token length is 40", "my secret prompt is long",
    "a pin on the map", "I like tokens",
])
def test_and_these_still_pass(text):
    assert not A.looks_like_secret(text)


def test_distinctive_words_are_three_letters_or_more_and_not_stop_words():
    assert A.distinctive("show the files in alpha/notes and my 5 b.txt") == {"alpha", "notes", "b.txt"}
    assert A.distinctive("List our files with the Notes") == {"notes"} and A.distinctive("it is a to do") == set() and A.distinctive("") == set()


def test_a_slot_that_was_not_used_for_200_writes_has_lost_half_its_strength():
    assert A.HALF_LIFE == 200
    a = A.Assoc(8)
    i, _ = a.write(addr("x"), (), val("x"), strength=2.0)
    a.clock += 200
    assert abs(a.effective(a.slots[i]) - 1.0) < 1e-9
