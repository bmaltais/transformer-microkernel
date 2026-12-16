# brains

The tool of the brains layer that chooses who answers (design: brains PR 3, the `pick` seam; written inside tmk by its own brain, 2026-12-16).

- `pick ROLE TASK NEED NOW RAND [AFTER [LOG]]` prints `BRAIN MODEL EFFORT` (`-` is the brain's own default; for now always `BRAIN - -`). The host runs it as a quiet line before a brain call when it is installed, and checks the answer; a missing tool, a wrong answer, a timeout or a `pick` that web text shaped falls back to the first allowed brain. A role that pins a brain (`/etc/brains/roles`) is not passed to it.
- It reads the names in `/etc/brains` (not `off` or `roles`, nor the hidden ones) and `/var/brains/log`. A brain's score is `100 * passes / (tries + 2)`, less a point for every 1000 of its average cost and about a point for every 3.6 s of average time (30 s at most); a `corrected` line takes a pass back; a brain `down` in the last 60 s or named in `AFTER` sits out; one call in 10 (`RAND % 10 == 0`) takes the brain with the fewest tries. Lines of the same role and task count when there are any. `LOG` reads another log, for tests.
- Not in a world until `:pack add brains`: routing among several brains is the person's choice, and does not start as a side effect of another pack. `:pack remove brains` puts every turn back on the first allowed brain.
- `agents/` holds the agent-CLI profiles (claude, grok, copilot), which the host reads; they are not part of the pack's tools.
