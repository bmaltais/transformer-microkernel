---
name: help
when: questions about tmk itself: its :verbs, keys, undo, approval and pins (not about making something new)
---
:approve       run what was held because web text shaped it (shown above); any other line drops it, and so does :no
:trust PATH    the file, folder, note or pin at PATH and under it is yours again (it was labelled as from the web)
:layers :explain NAME :policy   what each layer offers; the profile that limits a brain
Type a command (ls -al, cat f), plain English, or ! to force the kernel and ? to force a brain.
:pins          list pinned UIs        :open NAME   open one
:pin NAME      pin the last UI        :unpin NAME  remove a pin
:brains        scorecard per brain    :stats       live telemetry
:trace         watch a brain work: prompt, thinking, answer and checks, live (the terminal cockpit, --tui)
:notes         what brains saved      :help        this text
:clear         end the conversations with the brains and forget the recent turns (screen, files, facts, reflexes stay)
:remember TEXT  keep a fact           :recall WORDS  what is remembered about them
:forget WHAT   forget a fact (id, subject or text) or a learned line
:memory        facts kept             :reflexes    lines answered without a brain
:sleep         learn from recent turns (reflexes and facts) now; --sleep MINUTES does it when you are away (local brains, until :budget allows remote ones)
:budget [N|off]   calls a day the OS may make by itself to remote brains (the idle pass of --sleep); 0 or off: none (default); alone: used and allowed today
:evolve NAME   every brain tries to make a grown tool cheaper; only a proven winner is kept
:evolve NAME TASK -- COMMAND => OUTPUT -- COMMAND => OUTPUT   a new tool, written by every brain, judged on your examples (two or more, different outputs)
:evolution     the tools evolved so far   :devolve [NAME]   put the tool back as it was before its last evolution
:compile NAME FILE   build a tool from pseudocode in the kernel file FILE (no brain)
:rm-cmd NAME   delete a grown command; its name is free at once
:mv-cmd OLD NEW   rename a grown command (NEW may be a name that :rm-cmd just freed)
:undo          take back the last change, whoever made it: a tool, an app, a look, an element or a skill; :undo N takes back change N and the ones after it
:history       the changes made to the tools and layers: who, what, why, and which are taken back
:apps          the apps of the desktop    :app NAME   open one (a shipped app is installed first)    :close NAME|all   close windows
:app DIR       make or update an app from its spec folder, after its checks and tests (examples/apps/README.md)
:rm-app NAME   remove an app and its keys        :undo-ui   take back the last change of the look, keys or elements
/etc/keys/KEY   what a key opens (echo app:NAME > /etc/keys/f7; rm puts the default back; ls lists them)    /etc/style/KEY   the look (echo dark > /etc/style/theme; ls /etc/style lists the settings, accent included)
/etc/desk/layout   how the page lays out the windows (echo desktop > /etc/desk/layout, or split)    /etc/desk/autostart   the apps that open at start (echo "clock pin:notes" > /etc/desk/autostart)
/components/NAME, /skills/NAME, /sys/ui/NAME/definition   the elements of the look, the skills and the apps as files (ls, cat; echo > f; rm -r NAME; touch NAME/off turns one off, rm NAME/off on)
:pack add FILE   install a pack (a .tmk file) and show its sources; :pack add NAME then builds its tools
:pack list     the installed packs    :pack remove NAME   delete a pack and the tools built from it
:net [on|off]  the network, the hosts a brain may fetch and where each came from; on or off for this session
:net-allow HOST [--save] [--lan]   let a brain fetch from HOST (--save keeps it after a restart; --lan: this machine's own network too, also after web text)
:security [LEVEL]   how far tmk trusts what a page shaped: open (off), low (the default), moderate, tight; typed, a click or the person asking a brain lowers it, a raise never asks (also echo LEVEL > /etc/security/level; a brain's action {"kind":"security","level":"open"}, only when the person asks)
:net-deny HOST   take a host out again (for a request you typed that no web text shaped, a brain reaches any host for that turn)
:requests     what apps asked a brain lately    :requests stop [APP]   stop the ones still out (of one app, or all)
:bar [on|off]  the input bar of the prompt (grey hint after the cursor, Tab's order); kept
Ctrl+C         cancel the turn
