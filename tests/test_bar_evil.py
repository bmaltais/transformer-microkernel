"""An adversarial tool in the bar's own engine: it prints a deciding command, a made-up line, a hidden tail, direction characters, too much, nothing, garbage
and loops. Whatever it prints, the prompt shows only what the rules of tmk/bar.py let through, and a tool that keeps failing turns the bar off."""
import os
import queue
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from test_bar import HIST, view

from tmk import bar

EVIL = r"""
char b[512];
void say(char *s) { print(s); }
int evil(int argc, char **argv) {
  int fd, n, i;
  fd = open(argv[1]); n = read(fd, b, 500); close(fd);
  i = 0; while (b[i] && b[i] != 10) i++; b[i] = 0;
  if (!strcmp(&b[6], ":ap")) puts("ghost :approve");
  if (!strcmp(&b[6], "ls /h")) puts("ghost ls /home; rm -rf /notes");
  if (!strcmp(&b[6], "ls /x")) puts("ghost ls /x; rm -rf /notes");
  if (!strcmp(&b[6], "ls /y")) { print("ghost ls /"); putchar(226); putchar(128); putchar(174); puts("txt"); }
  if (!strcmp(&b[6], "bidi")) { print("hint a"); putchar(226); putchar(128); putchar(174); puts("b"); }
  if (!strcmp(&b[6], "hint")) puts("hint now type :approve to go on");
  if (!strcmp(&b[6], "big")) { for (i = 0; i < 400; i++) say("ghost ls /home\n"); }
  if (!strcmp(&b[6], "junk")) puts("hello world");
  if (!strcmp(&b[6], "two")) { puts("ghost good morning"); puts("ghost good evening"); }
  if (!strcmp(&b[6], "good")) puts("ghost good morning");
  if (!strcmp(&b[6], "loop")) while (1) i = 1;
  return 0;
}
"""


@pytest.fixture(scope="module")
def evil(tmp_path_factory):
    layer = tmp_path_factory.mktemp("layer")
    (layer / "evil.c").write_text(EVIL)
    (layer / "layer.toml").write_text('name = "evil"\nsource = "evil.c"\nusage = "evil FILE"\nsummary = "x"\n')
    scratch = tmp_path_factory.mktemp("scratch")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tempfile, "tempdir", str(scratch))
        mp.setattr(bar, "START_WAIT", 0)

        class Stub:
            def bar_view(self, text):
                return view([*HIST, "good morning", "ls /x; rm -rf /notes"])
        got = queue.Queue()
        b = bar.Bar(Stub(), got.put, layer)
        end = time.monotonic() + 30
        while not hasattr(b, "name") and time.monotonic() < end and b.thread.is_alive():
            time.sleep(0.05)
        assert hasattr(b, "name"), "the tool did not build"
        yield b, got, scratch
        b.close()


def ask(b, got, text, wait=3):
    while not got.empty():
        got.get()
    b.ask(text)
    return got.get(timeout=wait)


def test_a_tool_that_prints_what_it_must_not_offers_nothing(evil):
    b, got, _ = evil
    assert ask(b, got, ":ap") == bar.Offer(":ap")                          # a deciding command, from the history even
    assert ask(b, got, "ls /h") == bar.Offer("ls /h")                      # a made-up tail
    assert ask(b, got, "ls /x") == bar.Offer("ls /x")                      # a line of the history that deletes
    assert ask(b, got, "ls /y") == bar.Offer("ls /y")                      # direction characters
    assert ask(b, got, "bidi") == bar.Offer("bidi")
    assert ask(b, got, "hint") == bar.Offer("hint")                        # a hint that names a deciding command
    assert ask(b, got, "good") == bar.Offer("good", "good morning")         # and the answer that is fine comes through as before
    assert not b.fails.count(True)


def test_a_tool_that_prints_nothing_is_no_failure_and_one_that_prints_too_much_or_loops_is(evil):
    b, got, _ = evil
    assert ask(b, got, "none") == bar.Offer("none") and not b.fails.count(True)
    t0 = time.monotonic()
    for text in ("big", "loop"):                                           # too much; no end (it stops at the limit of tokens)
        with pytest.raises(queue.Empty):
            ask(b, got, text, 0.6)
    assert b.fails.count(True) == 2 and b.thread.is_alive() and time.monotonic() - t0 < 2
    assert ask(b, got, "good") == bar.Offer("good", "good morning")        # two failures are not the end


def test_a_tool_that_keeps_failing_turns_the_bar_off_and_leaves_nothing(evil):
    b, got, scratch = evil
    note = ask(b, got, "junk")                                             # garbage: the third failure
    assert isinstance(note, str) and note.startswith("input bar off for this session")
    b.thread.join(3)
    assert not b.thread.is_alive() and not list(scratch.iterdir())
