"""The text of the brain's prompt lives in shipped skills (packs/skills): these read it for the tests that held it as strings of tmk/."""
from tmk import skills

ACTIONS, DEFINITION = "THE ACTIONS ON APPS", "THE APP DEFINITION"


def text(name):
    return skills.shipped()[name].text


def help_text():
    return text("help")


def app_actions():
    """The action lines of gui-app: what `cockpit.APP_ACTIONS` was."""
    return text("gui-app").partition(ACTIONS)[2].partition("\n\n" + DEFINITION + "\n")[0].partition("\n")[2]


def app_reference():
    """The app definition guide of gui-app: what `apps.REFERENCE` was."""
    return text("gui-app").partition(DEFINITION + "\n")[2]


def tiny_c_example():
    """The program that tiny-c shows as its first example, and the second (the one that writes a file)."""
    body = text("tiny-c")
    first = body.partition('Example, build name "lines":\n')[2].partition("\nA tool that makes a file")[0]
    second = body.partition('(name "note"):\n')[2]
    return first, second
