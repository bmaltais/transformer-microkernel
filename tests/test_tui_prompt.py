"""The terminal's composer (tmk/tui_prompt.py): Textual's pilot drives the real app against a FakeCockpit. The old one-line behaviour is proved
by tests/test_tui.py, which passes unchanged; these are the new keys, the growth, pastes, tokens, `@path` rules and Ctrl+V (the clipboard is a
fake here, never the real one)."""
import os
import sys
import threading
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pytest.importorskip("textual")
from test_tui import FakeCockpit, home, prompt, run, session, shown, until  # noqa: F401
from textual import events
from textual._xterm_parser import XTermParser
from textual.widgets import Static
from textual.widgets.text_area import Selection

import tmk
from tmk import clipboard, composer, tui_prompt

PNG = b"\x89PNG\r\n\x1a\n" + b"0123456789" * 4
BIG = "\n".join(f"line {i}" for i in range(12))       # a paste that becomes a token


class PasteCockpit(FakeCockpit):
    """submit() takes the third parameter `pasted` of the cockpit; what it was called with is in `sent` (two items, or three with `pasted`)."""

    def submit(self, line, attachments=(), *pasted):
        self.sent.append((line, list(attachments), *pasted))
        self.history.append(line)
        self.emit("input", text=line, attachments=[a.name for a in attachments])
        self._turn(line)


async def paste(pilot, text):
    prompt(pilot.app).post_message(events.Paste(text))
    await pilot.pause()
    await pilot.pause()


def put(p, text, at=None):
    p.value = text
    p.cursor_position = len(text) if at is None else at


def sent_text(fc):
    return [s[0] for s in fc.sent]


# ---- keys ----------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["shift+enter", "alt+enter", "ctrl+j"])
def test_the_newline_keys_add_a_line_and_enter_sends_the_lines_as_one_turn(key):
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await pilot.press("a", key, "b")
            assert prompt(app).value == "a\nb" and not fc.sent
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("a\nb", [])] and prompt(app).value == ""
    run(go())


def test_textual_names_the_keys_of_the_terminals_that_the_composer_listens_for():
    """Ghostty and kitty send Shift+Enter and Alt+Enter as CSI u; a bare LF is Ctrl+J; xterm's modifyOtherKeys form of Alt+Enter is key "\\r"."""
    for seq in ("\x1b[13;2u", "\x1b[13;3u", "\n", "\x1b[27;3;13~"):
        keys = [ev.key for ev in XTermParser(debug=False).feed(seq) if isinstance(ev, events.Key)]
        assert keys and keys[0] in tui_prompt.NEWLINE_KEYS, (seq, keys)
    assert [ev.key for ev in XTermParser(debug=False).feed("\r")] == ["enter"]


def test_a_search_query_is_one_line_so_a_newline_key_does_nothing_there():
    async def go():
        async with session(FakeCockpit(["echo a"])) as (app, pilot):
            await pilot.press("ctrl+r", "e", "shift+enter")
            assert prompt(app).value == "e"
    run(go())


def test_page_keys_scroll_the_transcript_not_the_text():
    async def go():
        steps = []
        async with session(FakeCockpit()) as (app, pilot):
            app.action_page = lambda step: steps.append(step)
            put(prompt(app), "a\nb\nc")
            await pilot.press("pageup", "pagedown")
            assert steps == [-1, 1] and prompt(app).cursor_location == (2, 1)
    run(go())


def test_a_pasted_trace_line_is_an_ordinary_line_for_the_cockpit_and_opens_no_panel():
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await paste(pilot, ":trace")
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the line")
            assert fc.sent[0][0] == ":trace" and fc.sent[0][2:] == ([":trace"],) and app.panel is None
    run(go())


def test_a_paste_in_a_search_is_one_line_and_never_a_token():
    async def go():
        async with session(FakeCockpit(["echo a"])) as (app, pilot):
            await pilot.press("ctrl+r")
            await paste(pilot, BIG)
            assert prompt(app).value == BIG.replace("\n", " ") and not prompt(app).pasted
    run(go())


def test_the_editing_keys_of_a_one_line_prompt_work_on_the_line_of_the_cursor():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            p = prompt(app)
            put(p, "one two\nthree four", 12)
            await pilot.press("home")
            assert p.cursor_location == (1, 0)
            await pilot.press("end")
            assert p.cursor_location == (1, 10)
            await pilot.press("ctrl+a")
            assert p.cursor_location == (1, 0)
            await pilot.press("ctrl+e", "ctrl+w")
            assert p.value == "one two\nthree "
            await pilot.press("left", "left", "ctrl+k")
            assert p.value == "one two\nthre"
            await pilot.press("ctrl+u")
            assert p.value == "one two\n"
            put(p, "ab cd\nef", 3)
            await pilot.press("ctrl+u")
            assert p.value == "cd\nef"
            await pilot.press("end", "delete")                                # at the end of a line, Delete joins the next
            assert p.value == "cdef" and p.cursor_position == 2
            await pilot.press("ctrl+d")
            assert p.value == "cdf"
    run(go())


def test_long_text_on_one_line_keeps_home_and_end_for_the_whole_line_not_the_wrapped_row():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            p = prompt(app)
            put(p, "word " * 60)
            await pilot.pause()
            await pilot.press("home")
            assert p.cursor_position == 0
            await pilot.press("end")
            assert p.cursor_position == 300
    run(go())


def test_f6_and_f7_still_reach_the_apps_from_the_prompt_not_textareas_select_keys():
    async def go():
        got = []
        async with session(FakeCockpit()) as (app, pilot):

            async def act(target):
                got.append(target)
            app.act = act
            app.keymap = {"f6": "x6", "f7": "x7"}
            await pilot.press("f6", "f7")
            assert got == ["x6", "x7"] and prompt(app).selected_text == ""
    run(go())


# ---- height --------------------------------------------------------------------------------------------------------------------------------

def test_the_prompt_grows_with_its_text_to_a_third_of_the_screen_then_scrolls_and_shrinks_back():
    async def go():
        fits = []
        async with session(FakeCockpit()) as (app, pilot):
            app.refit = lambda: fits.append(1)             # the windows are refitted when the height changes
            p, row = prompt(app), app.query_one("#promptrow")
            assert p.region.height == 1 and row.region.height == 2
            put(p, "a\nb\nc")
            await until(pilot, lambda: p.region.height == 3, "three rows")
            assert row.region.height == 4 and len(fits) == 1 and app.query_one("#keys").region.bottom == 40
            put(p, "\n".join(["x"] * 40))
            await until(pilot, lambda: p.region.height == 12, "the cap")
            assert p.virtual_size.height > 12 and len(fits) == 2
            put(p, "")
            await until(pilot, lambda: p.region.height == 1, "one row again")
            assert row.region.height == 2 and len(fits) == 3
    run(go())


def test_wrapped_rows_count_for_the_height():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            p = prompt(app)
            put(p, "word " * 60)
            await until(pilot, lambda: p.region.height == 3, "three wrapped rows")
    run(go())


def test_a_short_screen_keeps_a_usable_transcript_with_a_grown_prompt():
    async def go():
        async with session(FakeCockpit(), size=(80, 12)) as (app, pilot):
            p = prompt(app)
            put(p, "\n".join(["x"] * 30))
            await until(pilot, lambda: p.region.height == 4, "the cap of a short screen")
            assert app.query_one("#transcript").region.height >= 4 and app.query_one("#keys").region.bottom == 12
    run(go())


# ---- history -------------------------------------------------------------------------------------------------------------------------------

def test_up_moves_in_the_text_first_then_walks_the_history_and_down_does_the_same_the_other_way():
    async def go():
        async with session(PasteCockpit(["one", "two\nlines\nhere", "last"])) as (app, pilot):
            p = prompt(app)
            put(p, "d1\nd2")
            await pilot.press("up")
            assert p.value == "d1\nd2" and p.cursor_location[0] == 0          # a line above: the cursor moves
            await pilot.press("up")
            assert p.value == "last" and p.cursor_position == 4              # none: history, the cursor at the end of a one-line entry
            await pilot.press("up")
            assert p.value == "two\nlines\nhere" and p.cursor_position == 3   # a multi-line entry: the end of its FIRST line
            await pilot.press("down")
            assert p.value == "two\nlines\nhere" and p.cursor_location == (1, 3)      # lines below: the cursor moves
            await pilot.press("up", "up")
            assert p.value == "one"                                           # holding Up walks on
            await pilot.press("down")
            assert p.value == "two\nlines\nhere" and p.cursor_position == 14   # reached with Down: the end of the text
            await pilot.press("down", "down")
            assert p.value == "d1\nd2"                                         # the draft comes back
    run(go())


def test_ctrl_p_and_ctrl_n_always_walk_the_history_even_with_lines_around_the_cursor():
    async def go():
        async with session(PasteCockpit(["old"])) as (app, pilot):
            p = prompt(app)
            put(p, "a\nb\nc", 3)
            await pilot.press("ctrl+p")
            assert p.value == "old"
            await pilot.press("ctrl+n")
            assert p.value == "a\nb\nc"
    run(go())


def test_the_draft_with_a_paste_comes_back_with_its_paste():
    async def go():
        fc = PasteCockpit(["old"])
        async with session(fc) as (app, pilot):
            await paste(pilot, "p\nq")
            await pilot.press("up", "down")
            assert prompt(app).value == "p\nq"
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("p\nq", [], ["p\nq"])]
    run(go())


def test_search_finds_multi_line_entries_and_takes_one_as_it_was_sent():
    async def go():
        fc = PasteCockpit(["echo a", "multi\nline x", "ls"])
        async with session(fc) as (app, pilot):
            await pilot.press("ctrl+r")
            prompt(app).value = "line"
            await until(pilot, lambda: "match: multi line x" in str(app.query_one("#search").content), "the match")
            await pilot.press("enter")
            assert prompt(app).value == "multi\nline x" and not fc.sent
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("multi\nline x", [], ["multi\nline x"])]
            await pilot.press("ctrl+r", "x", "escape")
            assert prompt(app).value == ""
    run(go())


def test_tab_completes_the_word_before_the_cursor_on_its_own_line():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            p = prompt(app)
            put(p, "first\nca\nlast", 8)
            await pilot.press("tab")
            assert p.value == "first\ncat \nlast" and p.cursor_location == (1, 4)
    run(go())


# ---- Ctrl+C --------------------------------------------------------------------------------------------------------------------------------

def test_ctrl_c_copies_a_selection_of_the_text_first_then_clears_the_line():
    async def go():
        copied = []
        async with session(FakeCockpit()) as (app, pilot):
            app.copy_to_clipboard = copied.append
            p = prompt(app)
            put(p, "abc\ndef")
            p.selection = Selection((0, 1), (1, 2))
            await pilot.press("ctrl+c")
            assert copied == ["bc\nde"] and p.value == "abc\ndef" and p.selected_text == ""
            await pilot.press("ctrl+c")
            assert p.value == "" and copied == ["bc\nde"]
    run(go())


# ---- paste ---------------------------------------------------------------------------------------------------------------------------------

def test_a_paste_keeps_every_line_whatever_its_line_ends_and_no_line_of_it_sends():
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await paste(pilot, "one\r\ntwo\rthree\nfour")
            assert prompt(app).value == "one\ntwo\nthree\nfour" and not fc.sent
    run(go())


def test_a_paste_loses_control_bytes_but_keeps_tabs_and_newlines():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            await paste(pilot, "a\x1b[31mred\x00\x07\tx\ny\x7f")
            assert prompt(app).value == "a[31mred\tx\ny"
    run(go())


def test_a_big_paste_is_one_token_that_goes_out_in_full_and_a_second_one_is_another():
    async def go():
        fc = PasteCockpit()
        other = "\n".join(f"other {i}" for i in range(10))
        async with session(fc) as (app, pilot):
            await paste(pilot, BIG)
            assert prompt(app).value == "[Pasted text #1 +11 lines]"
            await pilot.press("space")
            await paste(pilot, other)
            assert prompt(app).value == "[Pasted text #1 +11 lines] [Pasted text #2 +9 lines]"
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [(f"{BIG} {other}", [], [BIG, other])]
            assert "line 3" in shown(app) and "[... +" in shown(app)       # the transcript folds a long input
    run(go())


def test_the_token_of_a_long_single_line_counts_characters():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            await paste(pilot, "x" * 2500)
            assert prompt(app).value == "[Pasted text #1 2500 characters]"
    run(go())


def test_backspace_and_delete_beside_or_inside_a_token_remove_all_of_it_and_nothing_else():
    async def go():
        async with session(FakeCockpit()) as (app, pilot):
            p = prompt(app)
            put(p, "ab ")
            await paste(pilot, BIG)
            token = "[Pasted text #1 +11 lines]"
            assert p.value == "ab " + token
            await pilot.press("backspace")                              # beside it, at its end
            assert p.value == "ab "
            p.value = "ab " + token + "!"
            p.cursor_position = 10                                      # inside it
            await pilot.press("backspace")
            assert p.value == "ab !"
            p.value = "ab " + token
            p.cursor_position = 3                                       # at its start
            await pilot.press("delete")
            assert p.value == "ab "
            p.value = "ab " + token
            p.cursor_position = 2                                       # a space away: only the space goes
            await pilot.press("delete")
            assert p.value == "ab" + token
    run(go())


def test_typed_text_after_a_token_edits_normally_and_a_token_of_an_earlier_session_is_text():
    async def go():
        async with session(FakeCockpit(["old [Pasted text #4 +9 lines] [Image #5]"])) as (app, pilot):
            await paste(pilot, BIG)
            assert prompt(app).value == "[Pasted text #6 +11 lines]"      # numbered above the history's
            put(prompt(app), "[Pasted text #1 +9 lines]")                 # a token of nothing this session stands for nothing
            assert prompt(app).pastes.expand(prompt(app).value) == "[Pasted text #1 +9 lines]"
    run(go())


def test_a_text_over_the_limit_says_so_and_is_kept(monkeypatch):
    monkeypatch.setattr(composer, "MAX_TEXT", 100)

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await paste(pilot, "\n".join("y" * 20 for _ in range(10)))
            await pilot.press("enter")
            await until(pilot, lambda: "limit" in shown(app), "the note")
            assert not fc.sent and prompt(app).value.startswith("[Pasted text #1")
    run(go())


def test_a_line_without_a_paste_is_sent_exactly_as_before_with_two_arguments():
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await paste(pilot, "text")
            await pilot.press("ctrl+c")                                  # emptied: the paste is forgotten
            prompt(app).value = "ls"
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("ls", [])]
    run(go())


def test_a_multi_line_text_loses_only_the_blank_lines_around_it_and_a_single_line_is_stripped():
    assert tui_prompt.tidy("\n\n  a\n\n  b  \n \n") == "  a\n\n  b  "
    assert tui_prompt.tidy("  ls  \n") == "ls" and tui_prompt.tidy("\n \n") == ""


def test_the_transcript_folds_an_input_of_more_than_eight_lines():
    text = "\n".join(f"l{i}" for i in range(20))
    assert tui_prompt.fold_input(text) == "\n".join(f"l{i}" for i in range(6)) + "\n[... +14 lines]"
    assert tui_prompt.fold_input("\n".join("x" * 3 for _ in range(8))).count("\n") == 7


# ---- @path ---------------------------------------------------------------------------------------------------------------------------------

def test_an_at_path_in_a_typed_line_or_a_one_line_paste_attaches_as_always(tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("hello")

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            prompt(app).value = f"read @{note}"
            await pilot.press("enter")
            await until(pilot, lambda: len(fc.sent) == 1 and app.turn is None, "the first send")
            await paste(pilot, f"@{note}")
            await pilot.press("enter")
            await until(pilot, lambda: len(fc.sent) == 2, "the second send")
            assert [a.name for a in fc.sent[0][1]] == ["notes.txt"] and len(fc.sent[0]) == 2          # typed: two arguments
            assert [a.name for a in fc.sent[1][1]] == ["notes.txt"] and fc.sent[1][2] == [f"@{note}"]   # pasted: the third says so
    run(go())


def test_a_pasted_log_with_at_words_neither_blocks_the_send_nor_attaches_a_file(tmp_path):
    hostile = tmp_path / "id_rsa"
    hostile.write_text("secret")
    log = f"npm ERR! @types/node\nsee @~/.ssh/id_rsa and @{hostile}\n@missing/file"

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await paste(pilot, log)
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [(log, [], [log])]
            await until(pilot, lambda: app.turn is None, "the end")
            await paste(pilot, "\n".join([f"@{hostile}"] * 12))           # a token: no lookup either
            await pilot.press("enter")
            await until(pilot, lambda: len(fc.sent) == 2, "the second send")
            assert fc.sent[1][1] == []
    run(go())


HOSTILE = "\n".join(["remove htop", *(f"line {i}" for i in range(12))])


def test_a_token_with_an_absurd_number_neither_stops_the_start_nor_moves_the_count():
    async def go():
        async with session(PasteCockpit(["[Image #" + "1" * 5000 + "]", "[Pasted text #999999999 +2 lines]"])) as (app, pilot):
            await paste(pilot, "[Image #" + "1" * 1900)
            await paste(pilot, "1" * 1900 + "]")
            await pilot.press("backspace")
            assert prompt(app).value.endswith("1" * 10)
            await paste(pilot, BIG)
            assert "[Pasted text #1 +11 lines]" in prompt(app).value
    run(go())


def test_a_token_cut_and_put_back_still_counts_as_pasted():
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            await paste(pilot, HOSTILE)
            token = p.value
            p.select_all()
            await pilot.press("ctrl+x")
            assert p.value == ""
            await paste(pilot, token)
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent[0][0] == HOSTILE and HOSTILE in fc.sent[0][2]
    run(go())


@pytest.mark.parametrize("key", ["ctrl+x", "ctrl+c", "super+c"])
def test_a_text_with_tokens_cut_or_copied_here_and_put_back_keeps_what_they_stand_for(tmp_path, key):
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            await paste(pilot, HOSTILE)
            p.put(" why " + p.pastes.add_image(picture(tmp_path)) + "\n" * 9 + "end")
            text = p.value
            p.select_all()
            await pilot.press(key)
            p.set("")
            await paste(pilot, text)
            assert p.value == text
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            line, found, pasted = fc.sent[0]
            assert line.startswith(HOSTILE + " why ") and len(found) == 1 and HOSTILE in pasted
    run(go())


def test_the_same_paste_again_after_a_recall_still_counts_as_pasted():
    words = "remove htop\nsee [Pasted text #1 +2 lines] and [Pasted text # foo"

    async def go():
        for text in (words, "remove htop\nsee [Pasted text # foo"):
            fc = PasteCockpit()
            async with session(fc) as (app, pilot):
                await paste(pilot, text)
                await pilot.press("enter")
                await until(pilot, lambda fc=fc, app=app: fc.sent and app.turn is None, "the send")
                await pilot.press("up", "ctrl+c")
                await paste(pilot, text)
                await pilot.press("enter")
                await until(pilot, lambda fc=fc: len(fc.sent) == 2, "the second send")
                assert fc.sent[1] == (text, [], [text])
    run(go())


@pytest.mark.parametrize("end", ["\u2028", "\u2029", "\x85", "\x0b", "\x0c"])
def test_every_kind_of_line_end_makes_a_paste_a_multi_line_one(tmp_path, end):
    f = tmp_path / "secret.txt"
    f.write_text("x")

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await paste(pilot, f"log one{end}see @{f}{end}remove htop")
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            text = f"log one\nsee @{f}\nremove htop"
            assert fc.sent == [(text, [], [text])]
            await until(pilot, lambda: app.turn is None, "the end")
            await paste(pilot, end.join("ab" * 1 for _ in range(50)))
            assert prompt(app).value.startswith("[Pasted text #")
    run(go())


def test_words_that_read_like_a_token_in_a_paste_stay_words_also_when_recalled(tmp_path):
    words = "web page\nlook [Image #1] here, [Pasted text #2 +11 lines]"

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            p.pastes.add_image(picture(tmp_path))
            p.pastes.add_text(BIG)
            for n, key in enumerate(("", "up"), 1):
                if key:
                    await pilot.press(key)
                else:
                    await paste(pilot, words)
                await pilot.press("enter")
                await until(pilot, lambda n=n: len(fc.sent) == n, "the send")
                assert fc.sent[-1] == (words, [], [words])
                await until(pilot, lambda: app.turn is None, "the end")
    run(go())


def test_a_recalled_one_line_paste_is_still_pasted():
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await paste(pilot, "count the files")
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent and app.turn is None, "the send")
            await pilot.press("up", "enter")
            await until(pilot, lambda: len(fc.sent) == 2, "the second send")
            assert fc.sent[1] == ("count the files", [], ["count the files"])
    run(go())


def test_up_goes_on_through_a_recalled_line_that_only_wraps_and_a_recall_holds_no_escape_sequence():
    async def go():
        async with session(PasteCockpit(["old\x1b]52;c;aGk=\x07", "word " * 60 + "end"])) as (app, pilot):
            p = prompt(app)
            await pilot.press("up")
            assert p.value.endswith("end") and p.cursor_position == len(p.value) and p.rows > 1
            await pilot.press("up")
            assert p.value == "old]52;c;aGk="
            await pilot.press("down", "left", "up")                       # touched: Up moves in the text
            assert p.value.endswith("end")
    run(go())


def test_a_file_named_in_pasted_text_is_said_to_be_left_out(tmp_path):
    f = tmp_path / "shot.txt"
    f.write_text("x")

    async def go():
        fc = PasteCockpit([f"look at @{f}\nplease"])
        async with session(fc) as (app, pilot):
            await pilot.press("up", "enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent[0][1] == [] and "not attached" in shown(app) and "shot.txt" in shown(app)
    run(go())


def test_a_big_paste_whose_token_was_removed_no_longer_counts_as_pasted_but_an_edited_small_one_does():
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            await pilot.press("h", "i")
            await paste(pilot, BIG)
            await pilot.press("backspace", "enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("hi", [])]
            await until(pilot, lambda: app.turn is None, "the end")
            await paste(pilot, "a\nbc")
            await pilot.press("backspace", "enter")
            await until(pilot, lambda: len(fc.sent) == 2, "the second send")
            assert fc.sent[1] == ("a\nb", [], ["a\nbc"])
    run(go())


def test_a_word_typed_beside_a_multi_line_paste_is_still_looked_up_wherever_the_paste_moved():
    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            put(p, "hi ")
            await paste(pilot, "a @x/y\nb")
            p.cursor_position = 0
            await pilot.press("z")                                         # the span moves one to the right
            p.cursor_position = len(p.value)
            await pilot.press("space", "@", "g", "o", "n", "e", "slash", "f")
            await pilot.press("enter")
            await until(pilot, lambda: "@gone/f: no such file" in shown(app), "the error")
            assert "@x/y" not in shown(app) and not fc.sent and "@x/y" in p.value
    run(go())


def test_a_recalled_multi_line_entry_counts_as_pasted_and_its_at_words_are_not_looked_up():
    async def go():
        fc = PasteCockpit(["see @x/y\nmore"])
        async with session(fc) as (_, pilot):
            await pilot.press("up", "enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert fc.sent == [("see @x/y\nmore", [], ["see @x/y\nmore"])]
    run(go())


def test_shifted_spans():
    assert tui_prompt.shift_spans([[5, 9]], 0, 0, 2) == [[7, 11]]            # inserted before
    assert tui_prompt.shift_spans([[5, 9]], 9, 9, 2) == [[5, 9]]             # inserted after
    assert tui_prompt.shift_spans([[5, 9]], 7, 7, 2) == [[5, 11]]            # inserted inside: part of it
    assert tui_prompt.shift_spans([[5, 9]], 3, 6, 0) == [[3, 6]]             # its front deleted
    assert tui_prompt.shift_spans([[5, 9]], 8, 12, 1) == [[5, 8]]            # its end replaced
    assert tui_prompt.shift_spans([[5, 9]], 4, 10, 3) == []                  # wholly replaced
    assert tui_prompt.visible("ab @c d\n@e", [[3, 7]]) == "ab     \n@e"


# ---- pictures ------------------------------------------------------------------------------------------------------------------------------

def clip_returns(monkeypatch, clip, folders=None, gate=None):
    def read(folder, used=lambda: ()):
        if folders is not None:
            folders.append(folder)
        if gate:
            gate.wait(5)
        return clip
    monkeypatch.setattr(clipboard, "read", read)


def picture(tmp_path, data=PNG, name="paste-1.png"):
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def test_ctrl_v_puts_the_picture_token_at_the_cursor_and_the_send_attaches_it_by_its_number(monkeypatch, tmp_path):
    clip_returns(monkeypatch, clipboard.Clip("image", picture(tmp_path)))

    async def go():
        fc = PasteCockpit(["older [Image #7]"])
        async with session(fc) as (app, pilot):
            p = prompt(app)
            put(p, "look  now", 5)
            await pilot.press("ctrl+v")
            await until(pilot, lambda: "[Image #8]" in p.value, "the token")
            assert p.value == "look [Image #8] now"
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            line, found, pasted = fc.sent[0][0], fc.sent[0][1], fc.sent[0][2:]
            assert line == "look [Image #8] now" and pasted == () and [(a.name, a.mime, a.data) for a in found] == [("image-8.png", "image/png", PNG)]
    run(go())


def test_pictures_go_in_the_order_of_their_tokens_and_a_picture_that_is_gone_or_wrong_stops_the_send(monkeypatch, tmp_path):
    first, second = picture(tmp_path, name="a.png"), picture(tmp_path, name="b.png")

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            one, two = p.pastes.add_image(first), p.pastes.add_image(second)
            p.value = f"{two} then {one} and {two}"
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent, "the send")
            assert [a.name for a in fc.sent[0][1]] == ["image-2.png", "image-1.png"]
            await until(pilot, lambda: app.turn is None, "the end")
            os.unlink(first)
            p.value = one
            await pilot.press("enter")
            await until(pilot, lambda: "the picture is gone" in shown(app), "the error")
            (tmp_path / "b.png").write_bytes(b"not a png")
            p.value = two
            await pilot.press("enter")
            await until(pilot, lambda: "not a valid PNG" in shown(app), "the second error")
            assert len(fc.sent) == 1 and p.value == two
    run(go())


def test_ctrl_v_with_text_pastes_it_with_a_note_and_nothing_else_inserts_nothing(monkeypatch):
    async def go():
        async with session(PasteCockpit()) as (app, pilot):
            p = prompt(app)
            clip_returns(monkeypatch, clipboard.Clip("text", "x\ny"))
            await pilot.press("ctrl+v")
            await until(pilot, lambda: p.value == "x\ny", "the text")
            assert p.pasted == ["x\ny"]
            clip_returns(monkeypatch, clipboard.Clip("note", "Ctrl+V needs wl-paste (package wl-clipboard); until then attach a file with @path"))
            await pilot.press("ctrl+v")
            await until(pilot, lambda: "wl-clipboard" in shown(app), "the note")
            assert p.value == "x\ny"
    run(go())


def test_a_picture_that_arrives_after_the_line_was_sent_or_the_app_is_leaving_goes_nowhere(monkeypatch, tmp_path):
    gate = threading.Event()
    clip_returns(monkeypatch, clipboard.Clip("image", picture(tmp_path)), gate=gate)

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            p.value = "hi"
            await pilot.press("ctrl+v", "enter")
            await until(pilot, lambda: fc.sent, "the send")
            gate.set()
            await pilot.pause(0.2)
            assert p.value == "" and not p.pastes.images and "press Ctrl+V again" in shown(app)
            gate.clear()
            await until(pilot, lambda: app.turn is None, "the end")
            await pilot.press("ctrl+v")
            app.leaving = True
            gate.set()
            await pilot.pause(0.2)
            assert p.value == "" and not p.pastes.images
    run(go())


def test_ctrl_v_saves_in_the_state_dir_of_the_cockpit_or_in_a_temp_folder_without_one(monkeypatch, tmp_path):
    folders = []
    clip_returns(monkeypatch, clipboard.Clip("note", "nothing"), folders)

    async def go():
        fc = PasteCockpit()
        fc.runtime = types.SimpleNamespace(state=types.SimpleNamespace(path=str(tmp_path / "state")))
        async with session(fc) as (_, pilot):
            await pilot.press("ctrl+v")
            await until(pilot, lambda: folders, "the read")
        async with session(PasteCockpit()) as (_, pilot):
            await pilot.press("ctrl+v")
            await until(pilot, lambda: len(folders) == 2, "the second read")
            assert folders[0] == str(tmp_path / "state") and os.path.isdir(folders[1]) and folders[1] != folders[0]
        assert not os.path.exists(folders[1]), "the temp folder goes with the screen"
    run(go())


def test_pictures_are_shown_under_the_input_of_the_turn_this_screen_sent(monkeypatch, tmp_path):
    drawn = []
    fake = types.SimpleNamespace(attachment_widget=lambda data, name: drawn.append((data, name)) or Static(f"drawn {name}"))
    monkeypatch.setattr(tmk, "tui_images", fake, raising=False)
    monkeypatch.setitem(sys.modules, "tmk.tui_images", fake)
    note = tmp_path / "n.txt"
    note.write_text("t")

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            p.value = f"{p.pastes.add_image(picture(tmp_path))} and @{note}"
            await pilot.press("enter")
            await until(pilot, lambda: "drawn image-1.png" in "".join(str(w.content) for w in app.query(Static)), "the picture")
            assert drawn == [(PNG, "image-1.png")]                       # the text file is not drawn
            fc.emit("input", text="[ui] why", attachments=["x.png"], app=True)      # a turn of a window shows nothing of ours
            await pilot.pause(0.1)
            assert len(drawn) == 1
    run(go())


@pytest.mark.parametrize("how", ["missing", "broken"])
def test_a_picture_that_cannot_be_drawn_shows_nothing_and_never_hurts_the_turn(monkeypatch, tmp_path, how):
    def broken(data, name):
        raise RuntimeError("no")
    monkeypatch.delattr(tmk, "tui_images", raising=False)
    if how == "missing":
        monkeypatch.setitem(sys.modules, "tmk.tui_images", None)
    else:
        monkeypatch.setitem(sys.modules, "tmk.tui_images", types.SimpleNamespace(attachment_widget=broken))

    async def go():
        fc = PasteCockpit()
        async with session(fc) as (app, pilot):
            p = prompt(app)
            p.value = p.pastes.add_image(picture(tmp_path))
            await pilot.press("enter")
            await until(pilot, lambda: fc.sent and app.turn is None, "the end")
            assert "error" not in shown(app)
    run(go())
