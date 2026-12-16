"""The brain's prompt is text the person can read and edit (9a): the system prompt is the skill `core`, filled, and two sentences of the gate that stay in the host;
the language, the apps and the UI are skills a request carries when its words match. A real cockpit on a scratch state and a scripted brain."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import prompt_text as PT
from test_cockpit import FakeBrain, FakeRouter, reply, run
from test_desktop_cockpit import texts
from test_gate import more

from tmk import cockpit as C
from tmk import skills
from tmk.security import Trust

CORE = "/skills/core/skill.md"
MINE = "---\nname: core\nwhen: the system prompt of every brain\n---\nYou are my own brain, {commands} are mine. Answer in JSON.\n"
WRITER = """char buf[400];
int wcore(int argc, char **argv) {
  int fd, n;
  fd = open("/notes/core.md");
  if (fd < 0) { puts("no /notes/core.md"); return 1; }
  n = read(fd, buf, 399);
  close(fd);
  fd = fopen("/skills/core/skill.md", 1);
  if (fd < 0 || write(fd, buf, n) != n) { puts("cannot write"); return 1; }
  close(fd);
  return 0;
}"""


def system(ck):
    return ck._system()


def put_core(ck, text=MINE):
    ck.runtime.put_files({"/notes/core.md": text.encode()}, parents=True)
    ck.submit(f"cat /notes/core.md > {CORE}")


def asked(ck, line):
    """The prompt the scripted brain got for `line`."""
    brain = FakeBrain("b", [reply(say="ok")])
    ck.router = FakeRouter([brain])
    assert ck.submit(line)["ok"]
    return brain.calls[0][1]


# ---- done when 1 and 2: the strings are gone and the system text is small ------------------------------------------------------------------------------
def test_no_prompt_string_is_left_in_the_host_and_the_system_text_is_at_most_4_kb_with_the_desktop_on(ck):
    from tmk import apps, ui_schema
    for gone in ("SYSTEM", "APP_ACTIONS", "REMEMBER_ACTION", "TINY_C_EXAMPLE", "WRITES_EXAMPLE", "HELP"):
        assert not hasattr(C, gone), gone
    assert not hasattr(apps, "REFERENCE") and len(ui_schema.__doc__) < 600
    ck.desktop.ui.put_app("tally", apps.EXAMPLE, "user")
    text = system(ck)
    assert len(text) <= 4096, len(text)
    assert "Apps now: tally." in text and "Commands: " in text and "Grown here: none yet." in text and "/skills/tiny-c" in text and "{" + "commands}" not in text
    assert text.endswith(C.GATE_RULES) and '"kind":"remember"' in text


def test_the_core_skill_tells_the_brain_to_read_tiny_c_before_a_build():
    core = PT.text("core")
    assert "Before a build, read /skills/tiny-c" in core and "Before one, read /skills/ui" in core and "read /skills/gui-app first" in core
    assert len(core) <= 2550 and C.GATE_RULES not in core and "[/data]" not in core and "web shaped" not in core      # (the gate's sentences are not the person's to edit)


# ---- done when 3: a typed write changes the next conversation, :undo takes it back, nothing else may write it -------------------------------------------
def test_a_typed_write_to_core_is_the_next_system_text_and_undo_takes_it_back(ck):
    before = system(ck)
    put_core(ck)
    mine = system(ck)
    assert mine.startswith("You are my own brain, ") and "cat, " in mine.partition("are mine")[0] and mine.endswith(C.GATE_RULES) and mine != before      # the holes are filled, the gate is kept
    assert "[/data]" in mine and "waits for the user's approval" in mine
    brain = FakeBrain("b", [reply(say="ok")])
    ck.router = FakeRouter([brain])
    ck.submit("hello")
    assert brain.calls[0][0].startswith("You are my own brain")      # a new conversation is told the new text
    assert "core:" not in brain.calls[0][1]      # (core is the system prompt, not a skill of the index)
    assert ck.submit(":undo")["ok"] and system(ck) == before


def test_a_core_that_is_off_or_a_brains_is_not_used_and_the_person_is_told_once(ck):
    shipped = system(ck)
    put_core(ck)
    ck.submit("touch /skills/core/off")
    assert system(ck) == shipped and any("/skills/core is off" in t for t in texts(ck, "status"))
    n = len(texts(ck, "status"))
    system(ck)
    assert len(texts(ck, "status")) == n      # told once
    ck.skills.change(lambda doc: doc["skills"].__setitem__("core", {"when": "x", "text": "I am a brain's own system prompt", "ref": {}, "by": "brain:b"}) or doc["off"].clear(), "brain:b", "test")
    assert system(ck) == shipped and any("not yours" in t for t in texts(ck, "status"))


def test_a_skills_layer_that_cannot_be_read_leaves_the_shipped_core(ck, monkeypatch):
    shipped = system(ck)
    put_core(ck)

    def broken(*a, **k):
        raise RuntimeError("damaged")
    monkeypatch.setattr(ck.skills, "skills", broken)
    assert system(ck) == shipped


def test_help_prints_the_skill_and_the_edited_one_when_there_is_one(ck):
    ck.submit(":help")
    assert texts(ck)[-1] == PT.help_text() and ":approve" in PT.help_text()
    ck.runtime.put_files({"/notes/h.md": b"---\nname: help\nwhen: questions about tmk itself\n---\nmy own help\n"}, parents=True)
    ck.submit("cat /notes/h.md > /skills/help/skill.md")
    ck.submit(":help")
    assert texts(ck)[-1].strip() == "my own help"


def test_a_brains_write_to_core_is_denied_whether_it_persists_runs_or_asks_the_os_by_a_request_line_and_the_prompt_is_unchanged(ck):
    assert ck.runtime.build("wcore", WRITER, "wcore")["ok"]
    ck.runtime.put_files({"/notes/core.md": MINE.encode()}, parents=True)
    before = system(ck)
    assert not ck.submit("wcore")["ok"] and system(ck) == before and "core" not in ck.skills.doc["skills"]      # (typed too: a grown tool is a brain's code; only the person's own redirect, echo, cp or rm writes it)
    errors = "\n".join(texts(ck, "error"))
    assert "type the redirect" in errors and CORE in errors
    for action in ({"kind": "persist", "path": CORE, "text": MINE}, run(f"cat /notes/core.md > {CORE}"), run("rm -r /skills/core"), run("touch /skills/core/off"),
                   run("wcore"), run(f'echo "@run cat /notes/core.md > {CORE}" > /sys/req')):
        brain = FakeBrain("b", [reply(action), *[reply(say="no") for _ in range(4)]])
        ck.router = FakeRouter([brain])
        ck.submit("change my system prompt")
        assert system(ck) == before and "core" not in ck.skills.doc["skills"], action
        assert any("system prompt of every brain" in c[1] or "never made" in c[1] or "denied" in c[1] or "type the redirect" in c[1] or "own line" in c[1] for c in brain.calls[1:]), (action, brain.calls)      # the brain is told why
    ck.router = FakeRouter([FakeBrain("b", [reply({"kind": "persist", "path": "/skills/tip/skill.md", "text": "---\nname: tip\nwhen: always\n---\nbe brief"}), reply(say="done")])])
    ck.submit("make a skill")
    assert ck.skills.skills()["tip"].trust == Trust.MODEL      # (any other skill is still a brain's to write: a typed turn)


REQ_WRITER = WRITER.replace("wcore", "wreq").replace('fopen("/skills/core/skill.md", 1)', 'fopen("/sys/req", 1)')
SIDE_WRITER = WRITER.replace("wcore", "side").replace('fopen("/skills/core/skill.md", 1)', "fopen(argv[1], 1)")


def test_a_grown_tool_a_person_types_writes_no_skill_and_no_element_but_their_own_redirect_does(ck):
    assert ck.runtime.build("side", SIDE_WRITER, "side FILE")["ok"]
    ck.runtime.put_files({"/notes/core.md": b"---\nname: help\nwhen: questions about tmk itself\n---\nmy own help\n"}, parents=True)
    help_before = ck.skills.skills()["help"].text
    for path in ("/skills/help/skill.md", "/components/switch/element.css"):
        assert not ck.submit(f"side {path}")["ok"], path
        assert path in "\n".join(texts(ck, "error")) and "type the redirect" in texts(ck, "error")[-1], path
    assert ck.skills.skills()["help"].text == help_before and ck.skills.doc["skills"] == {} and ck.desktop.components.doc["elements"] == {}
    assert ck.submit("cat /notes/core.md > /skills/help/skill.md")["ok"] and ck.skills.skills()["help"].text.strip() == "my own help"      # (the person's own redirect)
    assert ck.submit("side /notes/out.txt")["ok"] and ck.submit("cat /notes/out.txt")["ok"] and "my own help" in texts(ck)[-1]      # (a grown tool still writes what is not the OS's own)


def test_a_grown_tool_that_writes_request_lines_cannot_make_the_os_write_a_skill_for_it(ck):
    assert ck.runtime.build("wreq", REQ_WRITER, "wreq")["ok"]
    ck.runtime.put_files({"/notes/core.md": f"@run cat /notes/mine.md > {CORE}\n".encode(), "/notes/mine.md": MINE.encode()}, parents=True)
    before = system(ck)
    for line in ("wreq", "echo hi | wreq", "ls; wreq"):
        assert not ck.submit(line)["ok"], line
        assert system(ck) == before and "core" not in ck.skills.doc["skills"], line
    assert "type the redirect" in "\n".join(texts(ck, "error"))
    assert ck.submit(f'echo "@run cat /notes/mine.md > {CORE}" > /sys/req')["ok"] and system(ck).startswith("You are my own brain")      # (the person's own request line)


def test_a_reflex_that_writes_a_skill_is_not_the_persons_own_write(ck):
    ck.router = FakeRouter([FakeBrain("b", [reply(run("touch /skills/help/off"))] * 3 + [reply(say="no")])])
    for _ in range(3):      # (the brain answers the person's own line: accepted, and the line becomes a reflex)
        assert ck.submit("turn my help off")["ok"]
    assert ck.submit("rm /skills/help/off")["ok"] and ck.skills.doc["off"] == []
    ck.submit("turn my help off")      # the replay is no brain answering the person's line (owner, 2026-12-16): nothing is written, and the brain is asked
    assert ck.skills.doc["off"] == [] and any("reflex" in e.get("text", "") for e in ck.events() if e["type"] in ("error", "status"))


def test_a_line_a_person_types_after_a_brain_answered_is_theirs_not_that_brains(ck):
    ck.router = FakeRouter([FakeBrain("b", [reply(say="hi")])])
    assert ck.submit("hello there")["ok"]
    ck.runtime.put_files({"/notes/core.md": MINE.encode()}, parents=True)
    assert ck.submit(f'echo "@run cat /notes/core.md > {CORE}" > /sys/req')["ok"]      # a request line the person typed
    assert system(ck).startswith("You are my own brain") and ck.skills.doc["skills"]["core"]["by"] == "user"
    assert ck.submit(":undo")["ok"] and "core" not in ck.skills.doc["skills"]


def test_web_text_a_click_a_clock_and_a_request_line_it_shaped_cannot_write_core(ck):
    assert ck.runtime.build("wcore", WRITER, "wcore")["ok"]
    ck.runtime.put_files({"/notes/page.txt": MINE.encode(), "/notes/core.md": MINE.encode()}, parents=True)
    ck.gate.labels.mark("/notes/page.txt", Trust.WEB)
    before = system(ck)
    ck.submit(f"cat /notes/page.txt > {CORE}")      # a typed line that read web text
    ck.submit(f'cat /notes/page.txt > /home/x; echo "@run cat /home/x > {CORE}" > /sys/req')
    for own in (False, True):      # an app's clock, and a click: a grown tool's write, and a redirect
        ck.app_event("run", "wcore", Trust.LOCAL, "clock", own=own)
        ck.app_event("run", f"cat /notes/core.md > {CORE}", Trust.LOCAL, "clock", own=own)
    assert system(ck) == before and ck._held == [] and "core" not in ck.skills.doc["skills"]
    assert "never made from text the web shaped" in "\n".join(texts(ck, "error")) and "only a line you typed" in "\n".join(texts(ck, "error"))


# ---- done when 4: a request carries the skill its words match ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("line, wanted", [("make a command that counts words", "tiny-c"), ("write a program that sums numbers", "tiny-c"), ("make a tally app", "gui-app+edit-app"), ("draw a form", "ui"),
                                          ("make f7 open the clock", "gui-app")])
def test_a_request_carries_the_skill_its_words_match_and_no_other(ck, line, wanted):
    prompt = asked(ck, line)
    carried = {n for n in skills.shipped() if f"Skill {n} (this request needs it" in prompt}
    assert carried == set(wanted.split("+")), carried      # ("app" is a word of edit-app's name: a request that says it carries both)
    assert f"{wanted.split('+')[0]}: " in prompt.partition("Skills (know-how")[2]      # and the index lists it, with every other skill but core


@pytest.mark.parametrize("line, path", [("switch to the dark theme", "/etc/style"), ("set the layout to split", "/etc/desk")])
def test_a_request_about_the_look_the_keys_or_the_desk_needs_no_skill_because_core_names_the_files(ck, line, path):
    brain = FakeBrain("b", [reply(say="ok")])
    ck.router = FakeRouter([brain])
    assert ck.submit(line)["ok"]
    assert "this request needs it" not in brain.calls[0][1] and path in brain.calls[0][0]      # (no 12 KB skill for one echo: the brain's system text says where the setting is)


def test_the_skills_that_move_hold_what_the_strings_held():
    assert "fopen(" in PT.text("tiny-c") and '"kind":"use"' in PT.text("gui-app") and '"kind":"app"' in PT.app_actions() and "pane" in PT.text("ui")
    assert all(skills.shipped()[n].text for n in ("core", "tiny-c", "ui", "help", "gui-app"))


# ---- a skill's text goes once to a conversation (the real-brain trial: 98 of 167 KB of history were copies of gui-app) -------------------------------------
class Chat(FakeBrain):
    """A brain that keeps a conversation (the cockpit records what it is asked), as the real ones do; `calls` hold each prompt."""
    context = 200_000

    def prepare(self, prompt, attachments):
        return [], prompt

    def chat(self, conversation, system, prompt, images, cancel, on_event=None):
        return self.ask(system, prompt, images, cancel)


def skill_copies(brain):
    return [p.count("Skill gui-app (this request needs it") for _, p, _ in brain.calls]


def test_a_skill_is_sent_once_per_conversation_then_named_and_sent_again_after_clear_or_an_edit(ck):
    brain = Chat("b", [reply(say="ok")] * 6)
    ck.router = FakeRouter([brain])
    for line in ("make a tally app", "make a timer app", "make a clock app"):
        assert ck.submit(line)["ok"]
    assert skill_copies(brain) == [1, 0, 0] and "Skill gui-app: as given earlier in this conversation." in brain.calls[1][1] and "Skill gui-app: as given" in brain.calls[2][1]
    assert len(brain.calls[1][1]) < len(brain.calls[0][1]) - len(PT.text("gui-app")) // 2
    assert ck.submit(":clear")["ok"] and ck.submit("make a game app")["ok"] and skill_copies(brain)[3] == 1      # a new conversation has not seen it
    ck.runtime.put_files({"/notes/g.md": b"---\nname: gui-app\nwhen: make or open an app\n---\nmy own app guide\n"}, parents=True)
    assert ck.submit("cat /notes/g.md > /skills/gui-app/skill.md")["ok"] and ck.submit("make a dice app")["ok"]
    assert "my own app guide" in brain.calls[4][1] and "Skill gui-app: as given" not in brain.calls[4][1]      # an edited skill is sent whole


def test_the_newest_copy_a_brain_holds_decides_whether_a_skill_is_named(ck):
    """An `:undo` back to an older text, and an edit that only cuts the end of the text, send the text whole: the brain holds the newest copy only."""
    brain = Chat("b", [reply(say="ok")] * 6)
    ck.router = FakeRouter([brain])
    v1 = ck._skills_on()["gui-app"].text
    assert ck.submit("make a tally app")["ok"]
    ck.runtime.put_files({"/notes/g.md": b"---\nname: gui-app\nwhen: make or open an app\n---\nmy own app guide\n"}, parents=True)
    assert ck.submit("cat /notes/g.md > /skills/gui-app/skill.md")["ok"] and ck.submit("make a timer app")["ok"]
    assert ck.submit(":undo")["ok"] and ck._skills_on()["gui-app"].text == v1
    assert ck.submit("make a clock app")["ok"] and skill_copies(brain)[-1] == 1 and "Skill gui-app: as given" not in brain.calls[-1][1]      # v1 is in an older prompt, v2 is the newest
    cut = v1.rstrip().rsplit("\n\n", 1)[0] + "\n"
    ck.runtime.put_files({"/notes/c.md": b"---\nname: gui-app\nwhen: make or open an app\n---\n" + cut.split("---\n", 2)[-1].encode()}, parents=True)
    assert ck.submit("cat /notes/c.md > /skills/gui-app/skill.md")["ok"] and ck._skills_on()["gui-app"].text != v1
    assert ck.submit("make a game app")["ok"] and skill_copies(brain)[-1] == 1 and "Skill gui-app: as given" not in brain.calls[-1][1]      # a cut text is a substring of the old copy: still sent
    assert ck.submit("make a dice app")["ok"] and skill_copies(brain)[-1] == 0 and "Skill gui-app: as given" in brain.calls[-1][1]


def test_a_conversation_that_was_compacted_gets_the_skill_again(ck):
    brain = Chat("b", [reply(say="ok")] * 3)
    ck.router = FakeRouter([brain])
    assert ck.submit("make a tally app")["ok"]
    ck._talks["b"].compact(ck._system())
    assert ck.submit("make a timer app")["ok"] and skill_copies(brain) == [1, 1]


def test_a_skill_read_whole_with_cat_or_grep_is_not_cut_at_8000_but_other_reads_are(ck):
    ck.runtime.put_files({"/notes/big.txt": b"y" * 20000}, parents=True)
    tail = ck._skills_on()["gui-app"].text.strip()[-200:-100]      # (the elements are filled in: the text a brain reads)
    for cmd, whole in (("cat /skills/gui-app/skill.md", True), ("cat /notes/big.txt", False), ("touch /notes/z; cat /skills/gui-app/skill.md", False)):
        brain = Chat("b", [more(run(cmd)), reply(say="ok")])
        ck.router = FakeRouter([brain])
        ck.submit("tell me about the weather")
        seen = brain.calls[1][1]
        assert ("more characters]" in seen) != whole and (tail in seen) == whole, (cmd, seen[-400:])


@pytest.mark.parametrize("cmd, reads", [("cat /skills/gui-app/skill.md", True), ("grep tmk /skills/gui-app/skill.md | head -n 5", True), ("ls /skills/gui-app/ref; cat /skills/ui/skill.md", True),
                                        ("cat /notes/a", False), ("cat /skills/ui/skill.md > /notes/a", False), ("cat /skills/ui/skill.md; rm /notes/a", False), ("echo /skills/x", False),
                                        ("ls /skills", True), ("head -50 /skills/gui-app/ref/talk.md", True), ("grep key /skills/gui-app/skill.md", True),
                                        ("cat /skills/x /notes/big", False), ("cat /skills/../notes/a", False), ("cat /notes/a | grep -v /skills/", False), ("cat /notes/a # /skills/", False),
                                        ("cat /notes/* /skills/a", False), ("cat /skills/a && rm /notes/a", False), ("cat /skills/a $(rm /notes/a)", False), ("cat /skills/a `rm /notes/a`", False),
                                        ("cat /skills/* ", False), ("cat /skills/a || rm /notes/a", False), ("tail /skills/gui-app/skill.md", True), ("tail -n 5 /skills/gui-app/skill.md", True), ("tail /notes/a", False)])
def test_only_a_line_that_reads_files_under_skills_counts_as_a_skill_read(cmd, reads):
    assert bool(C._SKILL_READ.fullmatch(cmd.strip())) is reads
