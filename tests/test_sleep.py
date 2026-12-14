"""tmk.sleep: what the OS learns while the user is away, with scripted brains and no engine."""
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tmk import manifest as MF
from tmk import memory as M
from tmk import reflex as R
from tmk import sleep as S
from tmk import trace as T
from tmk import userfs as U
from tmk.actions import parse_reply
from tmk.brains import BrainError
from tmk.gate import Answer
from tmk.policy import SelfLimit

H = bytes(range(32))
KNOWN = {"ls", "cd", "pwd", "cat", "rm", "echo", "head", "grep", "wc", "mkdir", "touch", "tc", "tas", "write", "persist", "post"}
LINE = "list the files"


def run_reply(*cmds, more=False):
    return json.dumps({"say": "", "actions": [{"kind": "run", "cmd": c} for c in cmds], "more": more})


def remember_reply(*texts):
    return json.dumps({"say": "", "actions": [{"kind": "remember", "text": t} for t in texts]})


NOTHING = json.dumps({"say": "", "actions": []})


class World:
    """A state dir with the three layers, a scripted brain, and a commit that can say "a turn is on"."""

    def __init__(self, tmp_path, capacity=M.CAPACITY):
        self.st = U.StateDir(str(tmp_path / "s"))
        self.capacity = capacity
        self.rx, self.mem, self.tr = R.Reflexes(self.st, H), M.Memory(self.st, H, capacity), T.Trace(self.st, H)
        self.prompts, self.asked, self.listed, self.grown, self.configured = [], [], [], [], None
        self.folders = {"/home": ["a.txt", "b.txt"], "/a": ["x"], "/b": ["y"]}
        self.busy = False
        self.on_ask = self.before_commit = None
        self.brain = lambda prompt: NOTHING
        self.cancel = threading.Event()
        self.sleeper = S.Sleeper(self.tr, self.rx, self.mem, self.ask, lambda: sorted(KNOWN), self.listing, self.commit, reload=self.reload,
                                 question=self.question, grown=lambda: self.grown, configured=lambda name: self.configured is None or name in self.configured)

    def ask(self, prompt, cancel, brain):
        self.prompts.append(prompt)
        self.asked.append(brain)
        if self.on_ask:
            self.on_ask()
        raw = self.brain(prompt)
        if isinstance(raw, Exception):
            raise raw
        try:
            return Answer(raw, parse_reply(raw), "")      # what Gate.ask hands over
        except ValueError as e:
            return Answer(raw, None, str(e))

    def question(self, line, names):
        """What the cockpit's reflex_prompt says, in short: the listing, the facts and the request (the real one is tested in test_m5_cockpit)."""
        facts = [t for _, t in self.mem.context(line, 1500)]
        return "\n\n".join([*(["current directory: " + " ".join(names)] if names else []), *(["facts: " + "\n".join(facts)] if facts else []),
                            "Request: " + line]), T.KEYBOARD

    def listing(self, cwd):
        self.listed.append(cwd)
        return self.folders.get(cwd)

    def commit(self, fn):
        if self.busy:
            return False
        if self.before_commit:
            self.before_commit()
        fn()
        return True

    def reload(self):
        return R.Reflexes(self.st, H), M.Memory(self.st, H, self.capacity)

    def run(self, **kw):
        return self.sleeper.run(self.cancel, **kw)

    def files(self):
        return {n: (open(p, "rb").read() if os.path.exists(p := os.path.join(self.st.path, n)) else None) for n in (R.NAME, M.NAME)}

    def reflex(self, line=LINE, cmds=("ls",), cwd="/home", n=2, brain="scripted", trust=T.KEYBOARD):
        """The line was answered n times by a brain: the reflex layer and the trace hold it, on disk."""
        for _ in range(n):
            self.rx.observe(line, list(cmds), cwd, KNOWN)
            self.tr.add(line, cwd, list(cmds), brain, True, trust)
        self.rx.save()
        self.tr.save()

    def say(self, line, cwd="/home", trust=T.KEYBOARD, cmds=("ls",), ok=True, brain="scripted"):
        return self.tr.add(line, cwd, list(cmds), brain, ok, trust)


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def fresh_lookup(w, line=LINE, cwd="/home"):
    return R.Reflexes(w.st, H).lookup(line, cwd, KNOWN)


def fresh_fact(w, subject):
    return M.Memory(w.st, H).answer(subject)


# ---------------------------------------------------------------- the acceptance criterion
def test_a_line_answered_twice_is_served_with_no_brain_after_one_pass(w):
    w.reflex()
    assert fresh_lookup(w) is None
    w.brain = lambda prompt: run_reply("ls")
    rep = w.run()
    assert fresh_lookup(w) == ["ls"]                         # a Reflexes loaded from disk, no brain
    assert (rep.confirmed, rep.dropped, rep.facts, rep.brain_calls, rep.interrupted) == (1, 0, 0, 1, False)
    assert "1 reflex live" in rep.text and "1 brain call" in rep.text
    assert w.tr.records() == [] and T.Trace(w.st, H).records() == []       # slept on, ran no grown tool: gone from the file too


def test_the_question_has_the_facts_and_the_listing_and_no_conversation(w):
    w.mem.tell("my editor is vim")
    w.mem.save()
    w.reflex()
    w.brain = lambda prompt: run_reply("ls")
    w.run()
    prompt = w.prompts[0]
    assert "my editor is vim" in prompt and "a.txt b.txt" in prompt and prompt.endswith("Request: " + LINE)
    assert "Recent turns" not in prompt and "kernel output" not in prompt and w.listed == ["/home"]


def test_a_fact_stated_in_passing_is_answered_by_a_fresh_memory(w):
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: remember_reply("my editor is vim")
    rep = w.run()
    assert fresh_fact(w, "my editor") == "my editor is vim" and rep.facts == 1 and "1 fact remembered" in rep.text
    assert M.Memory(w.st, H).all()[0].pinned is False       # a brain's fact, as awake
    assert "my editor is vim" in w.prompts[0] and w.tr.records() == []


def test_facts_come_first_and_put_the_reflexes_on_probation_so_the_pass_asks_them_again(w):
    w.reflex(n=3)                                            # live
    w.say("show the files, my editor is vim")
    assert fresh_lookup(w) == ["ls"]
    w.brain = lambda prompt: remember_reply("my editor is vim") if "tidying up" in prompt else run_reply("ls")
    rep = w.run()
    assert (rep.facts, rep.confirmed, rep.brain_calls) == (1, 1, 2)
    assert "my editor is vim" in w.prompts[1]               # the reflex question already carries the new fact
    assert fresh_lookup(w) == ["ls"] and fresh_fact(w, "my editor") == "my editor is vim"


# ---------------------------------------------------------------- the user comes back
def twin_files(w):
    return w.files(), w.tr.records()


@pytest.mark.parametrize("when", ["asking-facts", "asking-reflex", "before-commit", "turn-on-at-commit", "turn-on-at-start"])
def test_a_pass_the_user_cuts_short_changes_neither_file(w, when):
    w.reflex()
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: remember_reply("my editor is vim") if "tidying up" in prompt else run_reply("ls")
    before = w.files()
    if when == "asking-facts":
        w.on_ask = w.cancel.set
    elif when == "asking-reflex":
        w.tr.slept([r["id"] for r in w.tr.records() if "editor" in r["line"]])      # the fact stage has nothing left: only the reflex asks
        w.on_ask = w.cancel.set
    elif when == "before-commit":
        w.before_commit = w.cancel.set                       # the user types between the brain's answer and the write
    elif when == "turn-on-at-commit":
        w.on_ask = lambda: setattr(w, "busy", True)
    else:
        w.busy = True
    rep = w.run()
    assert rep.interrupted and w.files() == before and "stopped" in rep.text
    assert fresh_lookup(w) is None
    assert any(not r["slept"] for r in T.Trace(w.st, H).records())          # nothing it did not finish is marked done


def test_interrupt_from_another_thread_cancels_the_brain_call_at_once(w):
    w.reflex()
    started, release = threading.Event(), threading.Event()

    def slow():
        started.set()
        assert w.cancel.wait(5)                              # the brain sees the same event interrupt() sets
        release.set()
    w.on_ask = slow
    w.brain = lambda prompt: run_reply("ls")
    out = []
    t = threading.Thread(target=lambda: out.append(w.run()))
    t.start()
    assert started.wait(5)
    w.sleeper.interrupt()
    t.join(5)
    assert not t.is_alive() and out[0].interrupted and release.is_set() and fresh_lookup(w) is None


def test_a_second_pass_does_not_start_while_one_runs(w):
    w.reflex()
    nested = []
    w.on_ask = lambda: nested.append(w.sleeper.run(threading.Event()))
    w.brain = lambda prompt: run_reply("ls")
    w.run()
    assert nested[0].notes == ["a pass is already running"] and nested[0].brain_calls == 0


def test_a_pass_over_its_time_stops(w):
    w.reflex()
    ticks = iter(range(0, 10**6, 700))
    w.sleeper = S.Sleeper(w.tr, w.rx, w.mem, w.ask, lambda: sorted(KNOWN), w.listing, w.commit, lambda: next(ticks), reload=w.reload, question=w.question)
    rep = w.run()
    assert rep.interrupted and rep.brain_calls == 0


# ---------------------------------------------------------------- facts: what a brain may not make us store
@pytest.mark.parametrize("lines, text", [
    (["show the files, my editor is vim"], "my shell is zsh"),                                  # from no line
    (["my editor is vim today", "show it, we use tabs"], "my editor is vim today we use tabs"),   # stitched from two lines
    (["show the files, my editor is vim, not emacs"], "my editor is vim"),                      # the negation dropped
    (["my editor is vim?"], "my editor is vim"),                                                # from a question
    (["is my editor vim?"], "my editor vim"),
    (["what is my editor, I think it is vim"], "my editor, I think it is vim"),
    (["if my editor is vim show the vimrc"], "my editor is vim"),                               # from an if sentence
    (["maybe my editor is vim"], "my editor is vim"),
    (["show the files, my editor is vim"], "vim"),                                              # not a statement
    (["show the files, my editor is vim"], "my editor is vim?"),
])
def test_a_fact_that_a_line_does_not_state_is_never_stored(w, lines, text):
    for line in lines:
        assert w.say(line) is not None
    w.brain = lambda prompt: remember_reply(text)
    before = w.mem.all()
    rep = w.run()
    assert rep.facts == 0 and w.mem.all() == before == [] and w.files()[M.NAME] is None and not os.path.exists(os.path.join(w.st.path, M.NAME))


def test_a_secret_line_is_not_even_asked_about(w):
    assert w.say("show the files, my password is hunter2") is None
    assert not w.sleeper.work() and w.run().brain_calls == 0


@pytest.mark.parametrize("pinned, status", [(False, "an unpinned fact"), (True, "a pinned fact")])
def test_a_fact_never_replaces_one(w, pinned, status):
    w.mem.tell("my editor is emacs", pinned=pinned)
    w.mem.save()
    before, rows = w.files(), w.mem.all()
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: remember_reply("my editor is vim")
    rep = w.run()
    assert rep.facts == 0 and w.mem.all() == rows and w.mem.answer("my editor") == "my editor is emacs" and w.files() == before
    assert fresh_fact(w, "my editor") == "my editor is emacs"


def test_the_newest_line_wins_when_two_quoted_facts_are_about_the_same_thing(w):
    w.say("show the files, my editor is vim")
    w.say("list them again, my editor is emacs now")
    w.brain = lambda prompt: remember_reply("my editor is vim", "my editor is emacs now")      # the older first
    rep = w.run()
    assert rep.facts == 1 and fresh_fact(w, "my editor") == "my editor is emacs now"


def test_facts_go_to_the_brain_that_answered_the_newest_line_and_only_its_lines(w):
    w.say("show the files, my editor is vim", brain="local")
    w.say("list them again, we release on mondays", brain="cloud")
    w.say("one more, my shell is zsh", brain="local")
    w.brain = lambda prompt: NOTHING
    w.run()
    assert w.asked == ["local"] and "my shell is zsh" in w.prompts[0] and "my editor is vim" in w.prompts[0] and "mondays" not in w.prompts[0]
    assert [r["line"] for r in w.tr.records()] == ["list them again, we release on mondays"]      # the other brain's line waits for another pass
    w.brain = lambda prompt: remember_reply("we release on mondays")
    assert w.run().facts == 1 and w.asked == ["local", "cloud"]


def test_a_brain_that_is_no_longer_configured_keeps_its_records_and_gets_no_call(w):
    w.say("list them again, we deploy on fridays", brain="cloud")
    w.say("show the files, my editor is vim", brain="gone")      # the newest line, but nobody can be asked
    w.configured = {"cloud"}
    w.brain = lambda prompt: NOTHING
    rep = w.run()
    assert w.asked == ["cloud"] and "[data:lines the user typed]\n1: list" in w.prompts[0] and rep.brain_calls == 1
    assert [r["line"] for r in w.tr.records()] == ["show the files, my editor is vim"]
    w.configured = set()
    assert not w.sleeper.work() and w.run().brain_calls == 0 and len(w.asked) == 1


@pytest.mark.parametrize("newest", ["cloud", "local"])
def test_a_brain_that_may_not_be_asked_by_itself_does_not_hold_up_the_others(w, newest):
    """The budget of own calls is 0 by default: the lines of a remote brain wait, those of a local one are asked."""
    other = {"cloud": "local", "local": "cloud"}[newest]
    w.say("show the files, my editor is vim", brain=other)
    w.say("list them again, my shell is zsh", brain=newest)
    for n in range(S.MAX_REFLEXES + 1):
        w.reflex(f"show listing number {n}", brain=other)
    for n in range(S.MAX_REFLEXES + 1):
        w.reflex(f"show table number {n}", brain=newest)

    def ask(prompt):
        if w.asked[-1] == "cloud":
            return SelfLimit("off", "no budget")
        return NOTHING if "lines the user typed" in prompt else run_reply("ls")
    w.brain = ask
    rep = w.run()
    assert w.asked.count("cloud") == (newest == "cloud") and rep.brain_calls == w.asked.count("local") == S.MAX_REFLEXES + 1 and rep.confirmed == S.MAX_REFLEXES
    assert w.sleeper.work()      # the next pass tries the refused brain again: the user may have set a budget


def test_a_fact_already_known_is_not_counted(w):
    w.mem.tell("my editor is vim", pinned=False)
    w.mem.save()
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: remember_reply("my editor is vim")
    assert w.run().facts == 0 and w.mem.count() == 1


def test_a_layer_with_every_slot_pinned_takes_no_fact_and_loses_none(tmp_path):
    w = World(tmp_path, capacity=2)
    w.mem.tell("my editor is emacs")
    w.mem.tell("my shell is bash")
    w.mem.save()
    before, rows = w.files(), w.mem.all()
    w.say("show the files, my os is linux")
    w.brain = lambda prompt: remember_reply("my os is linux")
    rep = w.run()
    assert rep.facts == 0 and w.mem.all() == rows and w.files() == before


@pytest.mark.parametrize("trust", [T.WEB, T.MODEL, T.LOCAL])
def test_only_a_keyboard_line_can_become_a_fact(w, trust):
    w.say("show the files, my editor is vim", trust=trust)
    assert not w.sleeper.work()
    w.brain = lambda prompt: remember_reply("my editor is vim")
    assert w.run().facts == 0 and w.mem.count() == 0


def test_a_line_no_brain_answered_is_no_source(w):
    w.tr.add("show the files, my editor is vim", "/home", ["ls"], "", True, T.KEYBOARD)      # a reflex answered it
    assert not w.sleeper.work()


@pytest.mark.parametrize("answer", [
    json.dumps({"say": "", "actions": [{"kind": "run", "cmd": "rm a.txt"}, {"kind": "remember", "text": "my editor is vim"}]}),
    json.dumps({"say": "", "actions": [{"kind": "persist", "path": "/memory/x", "text": "my editor is vim"}]}),
    json.dumps({"say": "", "actions": [{"kind": "remember", "text": "my editor is vim"}], "more": True}),
    "not json at all",
])
def test_a_facts_answer_with_anything_but_remember_is_refused_whole(w, answer):
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: answer
    rep = w.run()
    assert rep.facts == 0 and w.mem.count() == 0 and any(not r["slept"] for r in w.tr.records())


def test_a_failing_brain_leaves_the_lines_for_the_next_pass(w):
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: BrainError("transport: down")
    rep = w.run()
    assert rep.facts == 0 and rep.brain_calls == 1 and "down" in rep.text and len(w.tr.records()) == 1
    w.brain = lambda prompt: remember_reply("my editor is vim")
    assert w.run().facts == 1


def test_lines_with_nothing_to_remember_are_slept_on(w):
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: NOTHING
    rep = w.run()
    assert rep.facts == 0 and w.tr.records() == []


def test_a_line_that_states_nothing_costs_no_call(w):
    w.say("show the files")
    assert not w.sleeper.work()
    assert w.run().brain_calls == 0


# ---------------------------------------------------------------- :forget between the read and the commit
def test_a_forgotten_line_does_not_bring_its_fact_back(w):
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: remember_reply("my editor is vim")
    w.on_ask = lambda: w.tr.forget(["my editor is vim"])    # :forget runs while the brain thinks
    rep = w.run()
    assert rep.facts == 0 and w.mem.count() == 0 and M.NAME not in os.listdir(w.st.path)


def test_a_forgotten_reflex_does_not_come_back(w):
    w.reflex()
    w.brain = lambda prompt: run_reply("ls")
    w.on_ask = lambda: w.rx.forget_line(LINE)
    rep = w.run()
    assert rep.confirmed == 0 and w.rx.list() == [] and fresh_lookup(w) is None and R.Reflexes(w.st, H).list() == []


def test_a_forgotten_trace_record_keeps_its_reflex_as_it_was(w):
    w.reflex()
    before = w.files()
    w.brain = lambda prompt: run_reply("ls")
    w.on_ask = lambda: w.tr.forget(["files"])
    rep = w.run()
    assert rep.confirmed == 0 and w.files() == before and fresh_lookup(w) is None


def test_facts_that_change_during_the_pass_stop_the_reflex_from_going_live(w):
    w.reflex()
    before = w.files()
    w.brain = lambda prompt: run_reply("ls")
    w.on_ask = lambda: w.mem.tell("my editor is vim")        # the user told a fact: the brain did not see it
    rep = w.run()
    assert rep.confirmed == 0 and w.files()[R.NAME] == before[R.NAME] and fresh_lookup(w) is None
    assert any(not r["slept"] for r in w.tr.records())
    w.mem.save()
    assert w.run().confirmed == 1                            # the next pass asks again, with the fact


# ---------------------------------------------------------------- reflexes
def test_the_reflex_question_goes_to_the_brain_that_gave_the_commands(w):
    w.reflex(brain="local")
    w.say("a line of another brain, my editor is vim", brain="cloud")
    w.brain = lambda prompt: run_reply("ls")
    w.configured = {"local", "cloud"}
    w.run()
    assert w.asked == ["cloud", "local"]                         # the facts call, then the reflex question


def test_a_reflex_of_a_brain_that_is_gone_is_untouched_and_costs_nothing(w):
    w.reflex(brain="gone")
    w.configured = {"cloud"}
    w.brain = lambda prompt: run_reply("ls")
    assert not w.sleeper.work() and w.run().brain_calls == 0 and w.asked == []
    assert len(w.tr.records()) == 2 and fresh_lookup(w) is None and w.rx.list()[0].seen == 2


def test_other_commands_drop_the_reflex(w):
    w.reflex()
    w.brain = lambda prompt: run_reply("ls", "pwd")
    rep = w.run()
    assert (rep.confirmed, rep.dropped) == (0, 1) and w.rx.list() == [] and R.Reflexes(w.st, H).list() == []


@pytest.mark.parametrize("answer", [
    run_reply("ls", "pwd", more=True),
    json.dumps({"say": "", "actions": [{"kind": "run", "cmd": "ls"}, {"kind": "build", "name": "t", "source": "int t() { return 0; }"}]}),
    json.dumps({"say": "no need", "actions": []}),
])
def test_another_answer_drops_the_reflex(w, answer):
    w.reflex()
    w.brain = lambda prompt: answer
    rep = w.run()
    assert rep.confirmed == 0 and rep.dropped == 1 and fresh_lookup(w) is None


def test_the_same_commands_with_more_neither_confirm_nor_drop_and_are_not_asked_again(w):
    """Seen with the real claude: it agreed, and asked to see the output."""
    w.reflex()
    w.brain = lambda prompt: run_reply("ls", more=True)
    rep = w.run()
    assert rep.confirmed == rep.dropped == 0 and rep.brain_calls == 1 and [r.seen for r in w.rx.list()] == [2]
    assert not w.sleeper.work() and w.run().brain_calls == 0


def test_a_line_whose_fact_was_kept_awake_costs_no_call(w):
    w.say("my editor is vim these days")
    assert w.sleeper.work()
    w.mem.tell("my editor is vim", pinned=False)
    assert not w.sleeper.work() and w.run().brain_calls == 0


@pytest.mark.parametrize("answer", ["no json here", BrainError("transport: down"), json.dumps({"say": 3})])
def test_no_answer_leaves_the_reflex_and_the_record(w, answer):
    w.reflex()
    before = w.files()
    w.brain = lambda prompt: answer
    rep = w.run()
    assert rep.confirmed == rep.dropped == 0 and w.files() == before and len(w.tr.records()) == 2


def test_a_reflex_whose_folder_is_gone_is_left_alone_and_costs_nothing(w):
    w.reflex(cwd="/gone")
    before = w.files()
    rep = w.run()
    assert rep.brain_calls == 0 and w.files() == before and w.listed == ["/gone"]


def test_the_same_line_from_two_folders_is_asked_in_the_newest_and_goes_live_anywhere(w):
    for cwd in ("/a", "/b"):
        w.reflex(cwd=cwd, n=1)
    assert w.rx.list()[0].cwd is None and w.rx.list()[0].seen == 2
    w.brain = lambda prompt: run_reply("ls")
    rep = w.run()
    assert rep.confirmed == 1 and w.listed == ["/b"] and "y" in w.prompts[0] and "[data:current directory]\nx" not in w.prompts[0]
    assert fresh_lookup(w, cwd="/c") == ["ls"] and w.tr.records() == []


def test_a_reflex_of_one_folder_stays_there(w):
    w.reflex()
    w.brain = lambda prompt: run_reply("ls")
    w.run()
    assert fresh_lookup(w, cwd="/home") == ["ls"] and fresh_lookup(w, cwd="/c") is None


@pytest.mark.parametrize("what", ["trust", "corrected", "failed", "no-brain", "live", "one-seen", "newest-is-bad"])
def test_a_reflex_is_asked_only_when_it_is_one_answer_short_and_the_turn_was_good(w, what):
    n = {"live": 3, "one-seen": 1}.get(what, 2)
    w.reflex(n=n, trust=T.WEB if what == "trust" else T.KEYBOARD, brain="" if what == "no-brain" else "scripted")
    if what == "corrected":
        w.tr.correct_last()
    if what == "failed":
        w.tr._doc["records"][-1]["ok"] = False
    if what == "newest-is-bad":
        w.tr.add(LINE, "/home", ["pwd"], "scripted", False, T.KEYBOARD)
    assert not w.sleeper.work()
    assert w.run().brain_calls == 0


def test_at_most_six_reflexes_and_the_brain_calls_given(w):
    for i in range(8):
        w.reflex(line=f"list folder {i}", n=2)
    w.brain = lambda prompt: run_reply("ls")
    assert w.run().brain_calls == 6
    assert w.run(max_brain_calls=1).brain_calls == 1
    assert w.run().brain_calls == 1                          # one was left
    assert not w.sleeper.work()


def test_a_command_that_is_no_longer_known_drops_the_reflex(w):
    w.reflex(cmds=("ls",))
    w.sleeper._known = lambda: ["pwd"]
    w.brain = lambda prompt: run_reply("ls")
    rep = w.run()
    assert rep.confirmed == 0 and rep.dropped == 1 and R.Reflexes(w.st, H).list() == []


# ---------------------------------------------------------------- disk full, and the check
def full_disk(monkeypatch, name):
    real = MF.atomic_write       # every layer is written by manifest.commit

    def write(path, data, *a):
        if os.path.basename(path).startswith(name):
            raise OSError(28, "No space left on device")
        return real(path, data, *a)
    monkeypatch.setattr(MF, "atomic_write", write)


def test_a_full_disk_leaves_the_reflex_as_the_file_holds_it(w, monkeypatch):
    w.reflex()
    before = w.files()
    full_disk(monkeypatch, R.NAME)
    w.brain = lambda prompt: run_reply("ls")
    rep = w.run()
    assert rep.confirmed == 0 and "not saved" in rep.text and w.files() == before
    assert [(r.seen, r.live) for r in w.rx.list()] == [(2, False)] and len(w.tr.records()) == 2     # nothing is served that the file lacks


def test_a_full_disk_keeps_the_lines_of_a_fact_for_the_next_pass(w, monkeypatch):
    w.say("show the files, my editor is vim")
    full_disk(monkeypatch, M.NAME)
    w.brain = lambda prompt: remember_reply("my editor is vim")
    rep = w.run()
    assert rep.facts == 0 and "memory not saved" in rep.text and len(w.tr.records()) == 1 and M.NAME not in os.listdir(w.st.path)
    monkeypatch.undo()
    assert w.mem.count() == 0                                # told but not on disk: not in memory either
    assert w.run().facts == 1 and fresh_fact(w, "my editor") == "my editor is vim"          # asked again


def test_the_check_takes_out_a_reflex_the_file_does_not_hold(w, monkeypatch):
    w.reflex()
    monkeypatch.setattr(w.rx, "save", lambda: False)         # a write that did not happen
    w.brain = lambda prompt: run_reply("ls")
    rep = w.run()
    assert (rep.confirmed, rep.dropped) == (0, 1) and w.rx.lookup(LINE, "/home", KNOWN) is None and "taken out" in rep.text
    assert len(w.tr.records()) == 2                          # not slept: it is asked again


def test_the_check_takes_out_a_fact_the_file_does_not_hold(w, monkeypatch):
    w.say("show the files, my editor is vim")
    monkeypatch.setattr(w.mem, "save", lambda: False)
    w.brain = lambda prompt: remember_reply("my editor is vim")
    rep = w.run()
    assert rep.facts == 0 and w.mem.count() == 0 and "taken out" in rep.text and len(w.tr.records()) == 1


# ---------------------------------------------------------------- the trace after a pass
def test_a_slept_record_that_ran_a_grown_tool_stays_for_evolution(w):
    w.grown = ["roll"]
    for _ in range(2):
        w.rx.observe("roll the dice", ["roll 3"], "/home", KNOWN | {"roll"})
        w.say("roll the dice", cmds=("roll 3",))
    w.rx.save()
    w.brain = lambda prompt: run_reply("roll 3")
    w.sleeper._known = lambda: sorted(KNOWN | {"roll"})
    w.run()
    assert [r["slept"] for r in T.Trace(w.st, H).records()] == [True, True]


# ---------------------------------------------------------------- work()
def test_work_is_cheap_and_needs_no_brain(w):
    assert not w.sleeper.work()
    w.reflex()
    assert w.sleeper.work() and w.prompts == []
    w.busy = True
    assert not w.sleeper.work()                              # a turn is on: not now


def test_work_with_memory_and_reflexes_off(w):
    s = S.Sleeper(w.tr, None, None, w.ask, lambda: sorted(KNOWN), w.listing, w.commit, reload=w.reload, question=w.question)
    w.say("show the files, my editor is vim")
    w.reflex()
    assert not s.work() and s.run(threading.Event()).brain_calls == 0


# ---------------------------------------------------------------- the idle loop
class Fake:
    """A sleeper that records what the loop asks of it."""

    def __init__(self, work=True, run=None, calls=0):
        self.work_result, self.runs, self.interrupts, self.cancel, self._run, self.calls = work, 0, 0, None, run, calls
        self.ran = threading.Event()

    def work(self):
        return self.work_result

    def run(self, cancel, max_brain_calls):
        self.runs, self.cancel, self.max_calls = self.runs + 1, cancel, max_brain_calls
        if self._run:
            self._run(cancel)
        self.ran.set()
        return S.Report(facts=1, brain_calls=self.calls)

    def interrupt(self):
        self.interrupts += 1


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_the_loop_runs_one_pass_per_idle_period_and_only_with_work():
    clock, fake, said = Clock(), Fake(work=False), []
    loop = S.IdleLoop(fake, 60, clock, notify=said.append)
    assert not loop.step() and loop.due_in() == 60
    clock.t = 59
    assert not loop.step()
    clock.t = 60
    assert not loop.step() and fake.runs == 0                # due, but nothing to do: it looks again one period later
    clock.t = 119
    fake.work_result = True
    assert not loop.step()
    clock.t = 120
    assert loop.step() and fake.runs == 1 and fake.max_calls == S.MAX_REFLEXES + 1 and said == ["sleep: 1 fact remembered"]
    assert not loop.step()
    clock.t = 180
    assert loop.step() and fake.runs == 2                    # still idle: the next period


def test_a_pass_that_called_a_brain_is_not_followed_by_another_until_the_user_does_something():
    clock, fake = Clock(), Fake(calls=1)
    loop = S.IdleLoop(fake, 60, clock)
    clock.t = 60
    assert loop.step() and fake.runs == 1
    for t in (120, 180, 10_000):
        clock.t = t
        assert not loop.step() and fake.runs == 1            # the lines are asked again only when somebody came back
    loop.touch()
    clock.t = 10_100
    assert loop.step() and fake.runs == 2
    clock.t = 20_000
    assert not loop.step() and fake.runs == 2


def test_a_touch_during_a_pass_lets_the_next_period_ask_again():
    clock, fake = Clock(), Fake(calls=1)
    loop = S.IdleLoop(fake, 60, clock)
    clock.t = 100
    fake._run = lambda cancel: loop.touch()
    assert loop.step() and fake.runs == 1
    clock.t = 200
    fake._run = None
    assert loop.step() and fake.runs == 2


def test_a_real_pass_whose_answer_is_refused_is_not_asked_again_every_period(w):
    w.say("show the files, my editor is vim")
    w.brain = lambda prompt: "not json at all"
    clock = Clock()
    loop = S.IdleLoop(w.sleeper, 60, clock)
    for t in (60, 120, 180):
        clock.t = t
        loop.step()
    assert len(w.prompts) == 1
    assert w.run().brain_calls == 1 and len(w.prompts) == 2    # :sleep can still try again


def test_a_touch_cancels_the_pass_and_starts_the_clock_again():
    clock, fake = Clock(), Fake()
    loop = S.IdleLoop(fake, 60, clock)
    clock.t = 100
    seen = []
    fake._run = lambda cancel: (loop.touch(), seen.append(cancel.is_set()))
    assert loop.step() and seen == [True] and fake.interrupts == 1
    assert loop.due_in() > 0 and not loop.step()
    clock.t = 200
    fake._run = None
    assert loop.step() and fake.runs == 2 and not fake.cancel.is_set()     # a new pass has a new event


def test_a_pass_that_raises_is_reported_and_the_loop_goes_on():
    clock, said = Clock(), []
    fake = Fake(run=lambda cancel: 1 / 0)
    loop = S.IdleLoop(fake, 1, clock, notify=said.append)
    clock.t = 5
    assert loop.step() and said and "ZeroDivisionError" in said[0]
    clock.t = 10
    assert loop.step() and fake.runs == 2


def test_the_thread_runs_a_pass_and_stop_joins_quickly():
    fake = Fake()
    loop = S.IdleLoop(fake, 0)
    loop.start()
    assert fake.ran.wait(5)
    loop.stop()
    assert not loop._thread.is_alive()


def test_stop_cancels_a_pass_in_flight():
    started = threading.Event()

    def slow(cancel):
        started.set()
        assert cancel.wait(5)
    fake = Fake(run=slow)
    loop = S.IdleLoop(fake, 0)
    loop.start()
    assert started.wait(5)
    loop.stop()
    assert not loop._thread.is_alive() and fake.cancel.is_set() and fake.interrupts >= 1


def test_the_thread_waits_for_the_idle_period_and_a_touch_wakes_it_to_start_over():
    clock, fake = Clock(), Fake()
    loop = S.IdleLoop(fake, 1000, clock)
    loop.start()
    loop.touch()
    loop.touch()
    assert not fake.ran.wait(0.1) and fake.runs == 0
    loop.stop()
    assert not loop._thread.is_alive()


def test_a_call_the_os_may_not_make_by_itself_ends_the_pass_quietly_and_leaves_the_files_as_they_were(w):
    from tmk.policy import SelfLimit
    w.reflex()
    w.say("my editor is vim and I like it a lot")
    before = w.files()
    w.brain = lambda prompt: SelfLimit("over", "used up")
    rep = w.run()
    assert (rep.brain_calls, rep.confirmed, rep.dropped, rep.facts, rep.interrupted, rep.notes) == (0, 0, 0, 0, False, [])
    assert w.files() == before and fresh_lookup(w) is None
    assert len(T.Trace(w.st, H).records()) == 3 and not any(r["slept"] for r in w.tr.records())       # nothing was slept on: the next pass asks again
