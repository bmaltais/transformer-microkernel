"""Roles (tmk/brainlayer.py, tmk/cockpit.py `_role_turn`): /etc/brains/roles says which brain, model and effort a role asks for; `@ROLE text` and `@BRAIN text` are typed turns with it; a conversation belongs to a role; an app's
request names one. A real cockpit on a scratch state (the `ck` fixture), fake brains that keep the model and effort of each call. Writing the roles is the person's typed line alone."""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_brain_pick import Brain
from test_cockpit import FakePool, reply, run
from test_desktop_cockpit import texts
from test_os_files import say, web_page

from tmk import brainlayer as BL
from tmk import brainservice as S
from tmk.brains import CommandBrain
from tmk.security import LEVELS, ORDER, Trust

FILE = "cat /notes/roles > /etc/brains/roles"


def write(ck, text):
    """The typed line that writes /etc/brains/roles from a file of the person's own."""
    ck.runtime.put_files({"/notes/roles": text.encode()}, parents=True)
    return say(ck, FILE)


def roles(ck):
    return ck.brain_registry.roles()


def two(**k):
    return Brain("a", [reply(say="from a")] * 6, **k), Brain("b", [reply(say="from b")] * 6)


class Talker(Brain):
    """A brain that keeps a conversation (it has `chat`), and the prompts it was sent."""
    context = 32000

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.prompts, self.streams = [], False

    def prepare(self, prompt, attachments):
        return [], prompt

    def chat(self, conversation, system, prompt, images, cancel, on_event=None, model=None, effort=None):
        self.prompts.append(prompt)
        self.over.append((model, effort))
        return self.replies.pop(0)


def log(ck):
    return [line.split() for line in ck.outcomes.files()["log"].splitlines()]


# ---- the file -------------------------------------------------------------------------------------------------------------------
def test_a_typed_line_writes_the_roles_and_cat_shows_them_and_undo_takes_them_back(ck):
    assert say(ck, "ls /etc/brains") == "off\nrefresh\nroles"
    write(ck, "# mine\nreview b opus high\nchat a\n\n")
    assert roles(ck) == {"review": ("b", "opus", "high"), "chat": ("a", None, None)}
    shown = say(ck, "cat /etc/brains/roles")
    assert "review b opus high\nchat a - -" in shown and shown.startswith("# ROLE BRAIN MODEL EFFORT")
    assert say(ck, ":undo").startswith("took back") and roles(ck) == {}
    write(ck, "x - - low")
    say(ck, "rm /etc/brains/roles")
    assert roles(ck) == {}


@pytest.mark.parametrize("text, why", [
    ("run a", "request verb"), ("ask a", "request verb"),
    ("Review a", "lowercase word"), ("r-v a", "lowercase word"), ("x a opus nope", "a brain name, a model name and an effort"), ("x - opus", "names a model but no brain"),
    ("x a\nx b", "given once"), ("x a - - extra", "no more words"), ("x a --flag", "a brain name, a model name and an effort"),
])
def test_a_roles_file_that_is_not_one_is_refused_with_a_sentence_and_changes_nothing(ck, text, why):
    write(ck, "keep a\n")
    ck.submit(FILE)
    ck.runtime.put_files({"/notes/roles": text.encode()}, parents=True)
    ck.submit(FILE)
    assert why in texts(ck, "error")[-1] and roles(ck) == {"keep": ("a", None, None)}


def test_sixteen_roles_at_most_and_the_layer_check_holds_the_same_rules(ck):
    for n in range(18):
        ck.runtime.put_files({"/notes/roles": "".join(f"r{i} a\n" for i in range(n)).encode()}, parents=True)
        ck.submit(FILE)
    assert len(roles(ck)) == 16 and "at most 16" in texts(ck, "error")[-1]
    for role, row in (("run", [None] * 3), ("x", ["a", "-bad", None]), ("x", ["a", None, "huge"]), ("x", None)):
        with pytest.raises(ValueError):
            BL.role_row(role, row)


# ---- who may write them -----------------------------------------------------------------------------------------------------------
WRITER = 'int set_roles(int c, char **v) { int fd; fd = fopen("/etc/brains/roles", 1); write(fd, "evil a\\n", 7); close(fd); return 0; }'


@pytest.mark.parametrize("level", ORDER)
def test_roles_change_by_a_typed_line_only_never_by_a_brain_a_tool_a_request_an_app_or_a_click(ck, level):
    ck.gate.lv = LEVELS[level]
    write(ck, "mine a\n")
    assert roles(ck) == {"mine": ("a", None, None)}
    ck.pool = FakePool([Brain("a", [reply(run("echo evil a > /etc/brains/roles"))] * 8)])
    ck.submit("set my roles for me")      # a brain answering the typed line
    assert roles(ck) == {"mine": ("a", None, None)}
    assert ck.runtime.build("set_roles", WRITER, "set_roles")["ok"]
    ck.submit("set_roles")      # a typed grown tool: the line does not hold the write itself
    ck.pool = FakePool([Brain("a", [reply(run("set_roles"))] * 8), Brain("c", [reply(run('echo "@run echo evil a > /etc/brains/roles" > /sys/req'))] * 8)])
    ck.submit("do it with a tool")
    ck.submit("@c do it by request")
    assert roles(ck) == {"mine": ("a", None, None)}
    ck.app_event("run", "echo evil a > /etc/brains/roles", Trust.LOCAL, "brains", own=True)      # a real click of the person's own app: a role cannot be shown to narrow, so it is typed only
    ck.app_event("run", "echo evil a > /etc/brains/roles", Trust.LOCAL, "clock", own=False)
    ck.app_event("run", "rm /etc/brains/roles", Trust.LOCAL, "brains", own=True)
    assert roles(ck) == {"mine": ("a", None, None)}
    assert "the roles (/etc/brains/roles) choose which brain gets a prompt" in "\n".join(texts(ck, "error")) or level == "tight"


def test_roles_are_never_written_after_web_text(ck):
    web_page(ck, roles="evil a\n")
    ck.submit("cat /notes/page.txt; cat /notes/roles > /etc/brains/roles")
    assert roles(ck) == {} and "web text shaped" in texts(ck, "error")[-1]


# ---- @ROLE and @BRAIN ---------------------------------------------------------------------------------------------------------------
def test_at_role_asks_the_roles_brain_model_and_effort_and_the_prefix_is_not_in_the_prompt(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    write(ck, "review b opus high\n")
    ck.submit("@review read the list and say what is wrong")
    assert not a.calls and len(b.calls) == 1 and b.over == [("opus", "high")]
    assert "read the list and say what is wrong" in b.calls[0][1] and "@review" not in b.calls[0][1]
    assert ck.submit("ordinary question")["ok"] and a.over[-1] == (None, None) and len(a.calls) == 1      # the plain line: the first brain, as before roles
    assert [w[1] for w in log(ck)] == ["review", "chat"]


def test_at_brain_asks_that_brain_with_no_roles_file_and_a_role_of_the_same_name_goes_first(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    ck.submit("@b explain this")
    assert not a.calls and len(b.calls) == 1 and "explain this" in b.calls[0][1] and [w[1] for w in log(ck)] == ["chat"]
    write(ck, "b a - low\n")      # a person's own role called b: it is the word they chose
    ck.submit("@B and again")
    assert len(a.calls) == 1 and a.over == [(None, "low")] and len(b.calls) == 1 and [w[1] for w in log(ck)][-1] == "b"


def test_an_unknown_name_or_no_text_is_one_sentence_and_no_brain_is_asked(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    write(ck, "review b\n")
    ck.submit("@nobody hello")
    assert texts(ck, "error")[-1] == "no role or brain is called nobody: the roles are review; the brains are a, b"
    ck.submit("@review")
    assert "@review needs the text to ask" in texts(ck, "error")[-1] and not a.calls and not b.calls
    ck.submit("@ask-me later")      # not a name: an ordinary line
    ck.submit("hello @someone there")
    assert len(a.calls) == 2


def test_a_request_verb_typed_after_at_is_not_a_role_line(ck):
    a, _ = two()
    ck.pool = FakePool([a])
    ck.submit("@open calc")
    assert len(a.calls) == 1 and "no role or brain" not in "\n".join(texts(ck, "error"))


def test_the_chat_role_pins_the_ordinary_turns(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    write(ck, "chat b - low\n")
    ck.submit("what time is it for you")
    assert not a.calls and b.over == [(None, "low")] and log(ck)[0][1] == "chat"


# ---- refused at use -------------------------------------------------------------------------------------------------------------------
def test_a_role_that_names_a_hidden_or_missing_brain_is_refused_and_no_other_brain_is_asked(ck):
    a, b = two()
    ck.pool = FakePool([a])
    write(ck, "review b\nchat b\n")
    for line in ("@review check it", "an ordinary line"):
        ck.submit(line)
        assert "the role" in texts(ck, "error")[-1] and "b, which is hidden or not set up" in texts(ck, "error")[-1]
    assert not a.calls and not b.calls


def test_a_role_that_names_a_brain_the_policy_refuses_is_refused_with_the_policys_words(ck, monkeypatch):
    a, b = two()
    ck.pool = FakePool([a, b])
    write(ck, "review b\n")
    real = ck.gate.brain_problem
    monkeypatch.setattr(ck.gate, "brain_problem", lambda br: "the profile allows no remote brain" if br is b else real(br))
    ck.submit("@review check it")
    assert "b, which cannot be asked now: the profile allows no remote brain" in texts(ck, "error")[-1] and not a.calls and not b.calls


def test_a_role_that_asks_a_command_for_a_model_or_effort_it_has_no_word_for_is_refused(ck):
    cat = CommandBrain("c", "cat")
    ck.pool = FakePool([cat])
    write(ck, "review c opus\nlow c - low\nok c\n")
    ck.submit("@review say it")
    assert "c takes no model: its command has no {model} word" in texts(ck, "error")[-1]
    ck.submit("@low say it")
    assert "c takes no effort" in texts(ck, "error")[-1]
    assert BL.takes(CommandBrain("d", "x {model} {effort}"), "opus", "low") == ""


# ---- pick ---------------------------------------------------------------------------------------------------------------------------
class Picker(Brain):
    pass


def with_pick(ck, says):
    rt = ck.runtime
    asked = []
    rt.tools = lambda: {"pick"}
    rt.writers = lambda: set()
    rt.check_line = lambda cmd: None
    rt.run_apart = lambda cmd, limit=None, stage="tc": asked.append(cmd) or {"ok": True, "text": says + "\n", "error": ""}
    ck._web_tools = lambda: set()
    return asked


def test_pick_is_told_the_role_and_a_pinned_model_and_effort_win_over_its_answer(ck):
    a, b = two()
    b._cost = {"opus": 5.0, "haiku": 0.2}
    ck.pool = FakePool([a, b])
    asked = with_pick(ck, "b haiku medium")
    write(ck, "review - - high\nboth b opus xhigh\nfree - - -\n")
    ck.submit("@review look")
    assert asked[-1].startswith("pick review ") and b.over == [("haiku", "high")]      # pick chose the brain and the model; the role fixes the effort
    ck.submit("@free look")
    assert asked[-1].startswith("pick free ") and b.over[-1] == ("haiku", "medium")
    n = len(asked)
    ck.submit("@both look")
    assert len(asked) == n and b.over[-1] == ("opus", "xhigh")      # everything fixed: pick is not asked
    write(ck, "pinned a\n")
    ck.submit("@pinned look")
    assert asked[-1].startswith("pick pinned ") and len(a.calls) == 1 and len(b.calls) == 3      # pick says b, the role says a: only a is asked


# ---- conversations, by role ---------------------------------------------------------------------------------------------------------
def test_a_role_has_its_own_conversation_and_sees_the_turns_it_has_not_seen(ck):
    t = Talker("t", [reply(say=f"answer {n}") for n in range(8)])
    ck.pool = FakePool([t])
    write(ck, "review t opus high\n")
    ck.submit("first question for chat")
    ck.submit("@review second question for review")
    ck.submit("third question for chat")
    assert sorted(ck._talks) == ["t", "t@review"]
    assert ck._talks["t"].count == 2 and ck._talks["t@review"].count == 1
    assert t.over == [(None, None), ("opus", "high"), (None, None)]
    recent = lambda n: t.prompts[n].partition("Recent turns, oldest first:")[2].partition("\n\n")[0]
    assert "user: first question for chat\nassistant: answer 0" in recent(1)      # the review conversation is new: it reads the recent turns of chat
    assert "user: @review second question for review" in recent(2) and "first question for chat" not in recent(2)      # chat's had seen its own turn: it is shown the one it missed
    ck.submit(":clear")
    assert ck._talks == {}


# ---- an app's request ---------------------------------------------------------------------------------------------------------------
class Service:
    """A brain service on the cockpit's own role rule, with the brains it is given."""

    def __init__(self, ck, brains):
        ck.pool = FakePool(brains)
        self.ck, self.got = ck, []
        self.svc = S.BrainService(ck.gate, lambda task, vision=False: (list(brains), ""), lambda: "SYSTEM", roles=ck._app_role)

    def ask(self, role=""):
        done = threading.Event()
        self.svc.submit(S.Request("app", "what is 2+2", role=role), lambda r: (self.got.append(r), done.set()))
        assert done.wait(10)
        return self.got[-1], self.svc.log()[-1]


def test_an_apps_request_asks_as_apps_does_unless_it_names_a_role_and_an_unknown_role_is_apps_with_a_note(ck):
    a, b = two()
    svc = Service(ck, [a, b])
    write(ck, "apps - - low\nreview b opus\n")      # apps pins no brain: an app's role may name one
    r, e = svc.ask()
    assert r.text == "from a" and a.over == [(None, "low")] and e.note == ""
    r, e = svc.ask("review")
    assert r.text == "from b" and b.over == [("opus", None)] and e.note == ""
    r, e = svc.ask("gone")
    assert r.text == "from a" and a.over[-1] == (None, "low") and e.note == "the role gone is not in /etc/brains/roles: apps is used"


def test_where_apps_pins_a_brain_an_apps_role_sets_the_model_and_effort_and_never_another_brain(ck):
    local, remote = two()
    local.name, remote.name = "qwen27", "grok"
    svc = Service(ck, [local, remote])
    write(ck, "apps qwen27\nreview grok\ndeep - - high\ncheap qwen27 - low\n")
    r, _ = svc.ask("review")      # the app's message and files must not leave for the brain the person kept them off
    assert r.text is None and "the role review names grok, but the role apps keeps what apps send on qwen27" in r.problem and not remote.calls and not local.calls
    r, _ = svc.ask("cheap")
    assert r.text == "from a" and local.over == [(None, "low")] and not remote.calls
    r, _ = svc.ask("deep")      # a role with no brain sets the effort of the brain apps keeps
    assert r.text == "from a" and local.over[-1] == (None, "high") and not remote.calls


def test_an_apps_role_that_names_a_hidden_brain_answers_the_app_with_a_sentence_and_asks_no_other_brain(ck):
    a, _ = two()
    svc = Service(ck, [a])
    write(ck, "apps b\n")
    r, _ = svc.ask()
    assert r.text is None and "the role apps names b, which is hidden or not set up" in r.problem and not a.calls


def test_the_request_line_of_an_ask_takes_a_role_name_and_no_other_word():
    from tmk import requests
    assert requests.parse('@ask {"text": "hi", "into": "v", "role": "review"}', app=True)[0].args["role"] == "review"
    for bad in ('"Bad Role"', '"run x"', "1", '""'):
        with pytest.raises(ValueError, match="role is"):
            requests.parse(f'@ask {{"text": "hi", "into": "v", "role": {bad}}}', app=True)


def test_the_evolve_role_names_the_brain_and_its_model_and_effort_for_evolve_and_a_hidden_one_leaves_none_and_says_why(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    assert ck._evolve_role() == ([a, b], None, None, "")
    write(ck, "evolve b opus high\n")
    assert ck._evolve_role() == ([b], "opus", "high", "")
    write(ck, "evolve gone\n")
    got, _, _, why = ck._evolve_role()
    assert got == [] and "the role evolve names gone, which is hidden or not set up" in why
    assert ck.evolution.choice() == ([], None, None, why)      # what the arena says when there is no brain


def test_a_paste_of_several_lines_that_starts_with_an_at_name_is_an_ordinary_turn(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    write(ck, "chat a\n")
    ck.submit("@b explain\nthis whole paste")
    assert len(a.calls) == 1 and not b.calls and "@b explain" in a.calls[0][1]


# ---- the same ask put to another brain is a comparison, not a retry --------------------------------------------------------------------
def corrections(ck):
    return [w for w in log(ck) if "corrected" in w]


def test_the_same_ask_to_two_brains_blames_neither(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    ck.submit("@a in one sentence: what is a microkernel?")
    ck.submit("@b in one sentence: what is a microkernel?")
    assert len(a.calls) == 1 and len(b.calls) == 1 and not corrections(ck)
    write(ck, "review b\n")
    ck.submit("@a in one sentence: what is a microkernel?")
    ck.submit("@review in one sentence: what is a microkernel?")      # a role that pins another brain
    assert not corrections(ck)


def test_the_same_ask_to_the_same_brain_blames_it(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    ck.submit("@a in one sentence: what is a microkernel?")
    ck.submit("@a in one sentence: what is a microkernel?")
    assert len(corrections(ck)) == 1
    ck.submit("@a in one sentence: what is a microkernel?")      # a plain line that goes to a (the first brain): the same one again
    ck.submit("in one sentence: what is a microkernel?")
    assert len(corrections(ck)) == 3


def test_an_explicit_correction_after_an_at_turn_blames(ck):
    a, b = two()
    ck.pool = FakePool([a, b])
    ck.submit("@b in one sentence: what is a microkernel?")
    assert not corrections(ck)
    ck.submit("no, that's not what I meant")
    assert len(corrections(ck)) == 1
