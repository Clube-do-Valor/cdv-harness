# Standing orders

The kickoff copied this file into the run's work folder (`brief.py orders`), and every child's brief
points at it. It binds the orchestrator and every child of the run. Rules the developer adds while
the run is open go at the end of this file, under "Added during the run"; the next session and
every new child read them from here.

1. **One piece per session.** The orchestrator's piece is one stage. A child's piece is one slice of
   the plan or one job (a review, a fix pass, a QA walk). A session ends when its piece is done or
   when its context nears about 300k tokens (the `context-line` hook says so after a tool call),
   whichever comes first: it commits, writes its handoff file `handoffs/<role>-NN.md` in the work
   folder, and stops. The handoff holds the state checked
   by command (HEAD, clean tree or not, which tests ran and their result), what is next, and what
   was not done.
2. **The orchestrator hands itself off too, and the run never waits for it.** At each stage
   boundary the orchestrator writes `handoffs/orchestrator-NN.md`, restarts its own thread with a
   fresh context through `profile.restart_tool` (a message that names this file, the run profile
   and the new handoff file), and ends the turn; the next session starts by itself and goes on with
   the next stage. When the restart call fails, it sends it once more. When `profile.restart_tool`
   is `none`, or the second call fails too, it goes on with the next stage in this same session and
   says so in the status line. A handoff is never a reason to end a turn waiting for the developer,
   and the developer is never asked how to continue. A fresh session's first action is
   `run_status.py show`: the stage recorded there wins over what a handoff file says.
3. **A finished child is never sent another message.** More work is a new child that starts from
   the handoff file. The review, the code review and QA never run in a builder's session.
4. **Do not poll a running child.** End the turn; its report wakes the orchestrator.
5. **Tests.** Before a commit, only the tests of the files touched, plus the formatter and static
   analysis on changed files. The whole suite runs in the pull request's pipeline.
6. **No card for a side finding.** A problem outside the task goes into `findings.md` of the work
   folder as one numbered line. When the run ends the developer gets one screen listing them.
7. **Hard rules for every child:** files through the file tools, never a heredoc; one plain command
   per Bash call; stay inside its worktree and the work folder; no production, no deploy, no merge;
   a command that would need an approval prompt is not run, because an unattended child that stops
   on a prompt never wakes the orchestrator; Conventional Commits in English with a scope and no
   `Co-Authored-By` trailer.
8. **The orchestrator's thread is the only place the developer follows the run.** A thread the run
   moved away from has said so in its last message, is finished, and relays nothing: report nothing
   to it and expect nothing from it.
9. **The run works toward its target without stopping.** It stops only at the stops its run profile
   lists, for a decision that is the developer's (through the question dialog), and at its end.
   Mechanics never stop it: a handoff, a restart, a worktree to cut, a child that failed or hit a
   limit (start a new child from its handoff file or from its last commit). When a mechanical step
   fails, take the fallback, note it in the work folder, and go on.
10. **While the developer is away** (`harness away on`), the orchestrator asks no question dialog:
   `away.py decide` takes the recommended option, or a judge child's choice when there is none, and
   logs it in `decisions.md` of the work folder. A judge child approves a ready plan
   (`away.py approve-plan`), and the run then stops at the open pull request. When the developer is
   back, `away.py back` gives them one list of every logged decision.
11. **A step of a few tool calls is the orchestrator's.** A card write, a Slack draft, a merge, a
   pipeline read: the orchestrator does it itself, never through a child. A child is for a piece of
   work (a slice, a review, a fix pass, a QA walk), not for a step the orchestrator's own session
   can do.
12. **The run lives in its worktree.** The orchestrator and every child work in the run's worktree,
   the path each brief names (`Worktree:`): a child is started from there, with no isolation of its
   own, and nobody builds in the main checkout or in another repository's checkout.
13. **The merge path waits for the card.** When the run goes past the open pull request, the
   orchestrator passes `--card <key or url>` to `after_pr.py run` on its first call, the card the
   pull request links, or `--card none` when it was opened without one: where
   `profile.ticket_system` is `notion` the script exits `2` without it, before anything is merged.
   After its merge and after its tag the script exits `4` and names the moment the card owes: the
   orchestrator writes it through `cdv-notion-ticket` and runs the script again.

## Added during the run

None yet.
