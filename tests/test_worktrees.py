"""`harness worktrees` (S5, D28): list per repository the worktrees whose branch is merged into the
default branch and whose tree is clean, with size and age; `--remove` removes only those rows after a
yes, with their run folders and QA containers. Git repositories with worktrees are built in a
temporary folder; `docker` is a fake on the PATH that logs its calls."""

import re
import sys

from helpers import HarnessTestCase

# A fake `docker`: `ps` prints the containers of $FAKE_DOCKER_PS (id, compose project, compose working
# dir, tab separated); every other call is logged to $FAKE_DOCKER_LOG.
FAKE_DOCKER = """#!{python}
import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
if args[:1] == ["ps"]:
    print(open(os.environ["FAKE_DOCKER_PS"]).read(), end="")
"""

SIZE_RE = r"\b\d+(\.\d)? (B|KB|MB|GB)\b"
AGE_RE = r"\b\d+d\b"


class WorktreesCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        docker = self.bin_dir / "docker"
        docker.write_text(FAKE_DOCKER.format(python=sys.executable))
        docker.chmod(0o755)
        self.docker_log = self.tmp / "docker.log"
        self.docker_log.write_text("")
        self.docker_ps = self.tmp / "docker-ps.txt"
        self.docker_ps.write_text("")
        self.env["PATH"] = f"{self.bin_dir}:{self.env.get('PATH', '')}"
        self.env["FAKE_DOCKER_LOG"] = str(self.docker_log)
        self.env["FAKE_DOCKER_PS"] = str(self.docker_ps)

    def repo_with_worktrees(self):
        """main, plus worktrees: merged (two, one holding a run folder), dirty after its merge,
        untracked file after its merge, unmerged, and fresh (cut from main, no commit of its own)."""
        repo = self.make_consumer(name="app")
        (repo / ".gitignore").write_text(".specs/\nRUN-*\n")
        self.commit_all(repo, "chore: ignore run folders")
        self.git(repo, "push", "-q", "origin", "main")
        self.trees = {}
        for name in ("merged", "merged-run", "dirty", "untracked", "unmerged", "fresh"):
            path = self.tmp / f"wt-{name}"
            self.git(repo, "worktree", "add", "-q", "-b", f"feat/{name}", str(path), "main")
            self.trees[name] = path
            if name == "fresh":
                continue
            (path / f"{name}.txt").write_text(name + "\n")
            self.git(path, "add", ".")
            self.git(path, "commit", "-q", "-m", f"feat: {name}")
            if name != "unmerged":
                self.git(repo, "merge", "-q", "--no-ff", "-m", f"Merged in feat/{name}", f"feat/{name}")
        self.git(repo, "push", "-q", "origin", "main")
        self.git(repo, "fetch", "-q", "origin")
        (self.trees["dirty"] / "dirty.txt").write_text("changed after the merge\n")
        (self.trees["untracked"] / "notes.txt").write_text("not committed\n")
        run = self.trees["merged-run"] / ".specs" / "features" / "invoice-export"
        run.mkdir(parents=True)
        (run / "run.yaml").write_text("schema: 1\n")
        (self.trees["merged-run"] / "src").mkdir()
        self.docker_ps.write_text(
            f"c1\tqa-merged-run\t{self.trees['merged-run']}/src\n"
            f"c2\tqa-dirty\t{self.trees['dirty']}\n"
            f"c3\tother\t{self.tmp}/elsewhere\n"
            # No compose label (a plain `docker run`): found by its bind mount inside the worktree.
            f"c4\t\t\t{self.trees['merged']}/src/app,qa_sessions\n"
            f"c5\t\t\t{self.tmp}/elsewhere/src,{self.tmp}/elsewhere/data\n"
        )
        self.docker_log.write_text("")
        return repo

    def worktrees(self, *args, stdin=None):
        from helpers import HARNESS, run  # noqa: PLC0415

        return run([sys.executable, HARNESS, "worktrees", *args], cwd=self.tmp, env=self.env, check=False,
                   input_text=stdin)

    def listed(self, repo):
        out = self.git(repo, "worktree", "list", "--porcelain").stdout
        return {line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("worktree ")}

    def docker_calls(self):
        return [line for line in self.docker_log.read_text().splitlines() if line and not line.startswith("ps")]


class WorktreesTest(WorktreesCase):
    def test_worktrees_lists_only_merged_clean_trees_and_removes_nothing(self):
        repo = self.repo_with_worktrees()
        before = self.listed(repo)
        proc = self.worktrees("--repo", str(repo))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = proc.stdout
        rows = [line for line in out.splitlines() if re.match(r"^\s*\d+\. ", line)]
        self.assertEqual(len(rows), 2, out)
        for name in ("merged", "merged-run"):
            row = next(r for r in rows if f" {self.trees[name]} " in r + " ")
            self.assertIn(f"feat/{name}", row)
            self.assertRegex(row, SIZE_RE)
            self.assertRegex(row, AGE_RE)
        for name in ("dirty", "untracked", "unmerged", "fresh"):
            self.assertNotIn(f"feat/{name}", out)
        self.assertNotIn(f" {repo} ", " ".join(rows) + " ")  # the main checkout is never a row
        run_row = next(r for r in rows if "feat/merged-run" in r)
        self.assertRegex(run_row, r"run folders?: 1")
        self.assertRegex(run_row, r"QA containers?: 1")
        self.assertRegex(out, re.escape(str(repo)))  # the header names the repository

        # It removes nothing: every worktree is still there, no container touched.
        self.assertEqual(self.listed(repo), before)
        for path in self.trees.values():
            self.assertTrue(path.is_dir())
        self.assertEqual(self.docker_calls(), [])

        # Asked from inside a linked worktree, the repository is the same; two repositories, two lists.
        proc = self.worktrees("--repo", str(self.trees["unmerged"]))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len([l for l in proc.stdout.splitlines() if re.match(r"^\s*\d+\. ", l)]), 2)
        other = self.make_consumer(name="other")
        proc = self.worktrees("--repo", str(repo), "--repo", str(other))
        self.assertIn(str(repo), proc.stdout)
        self.assertIn(str(other), proc.stdout)

    def test_worktrees_remove_takes_only_listed_rows_after_yes(self):
        repo = self.repo_with_worktrees()
        before = self.listed(repo)

        # No (and no answer at all): nothing is removed.
        for answer in ("n\n", ""):
            with self.subTest(answer=answer):
                proc = self.worktrees("--repo", str(repo), "--remove", stdin=answer)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertRegex(proc.stdout, r"nothing (was )?removed")
                self.assertEqual(self.listed(repo), before)
                self.assertEqual(self.docker_calls(), [])

        # `--worktree` narrows the list to one row: only that worktree goes.
        proc = self.worktrees("--repo", str(repo), "--worktree", str(self.trees["merged"]), "--remove", stdin="y\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.trees["merged"].exists())
        self.assertTrue(self.trees["merged-run"].is_dir())

        # Yes: the listed row goes with its run folder and its QA container; nothing else does.
        run_folder = self.trees["merged-run"] / ".specs" / "features" / "invoice-export"
        proc = self.worktrees("--repo", str(repo), "--remove", stdin="yes\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(run_folder.exists())
        self.assertFalse(self.trees["merged-run"].exists())
        self.assertEqual(self.listed(repo), before - {str(self.trees["merged"]), str(self.trees["merged-run"])})
        for name in ("dirty", "untracked", "unmerged", "fresh"):
            self.assertTrue(self.trees[name].is_dir(), name)
        self.assertEqual((self.trees["dirty"] / "dirty.txt").read_text(), "changed after the merge\n")
        removed = [c for c in self.docker_calls() if c.startswith("rm")]
        self.assertEqual(removed, ["rm -f c4", "rm -f c1"])  # c4 by its bind mount; c3 and c5 are not ours
        # The branches stay: only the worktrees go.
        self.assertTrue(self.git(repo, "rev-parse", "--verify", "-q", "feat/merged-run").stdout.strip())

    def test_worktrees_remove_never_deletes_tracked_files_of_a_run_folder(self):
        # A repository that versions its plan folders: `.specs/features/x/plan.md` is tracked, the run
        # file beside it is ignored. The worktree is merged and clean, so it is listed.
        repo = self.make_consumer(name="tracked")
        (repo / ".gitignore").write_text("run.yaml\n")
        self.commit_all(repo, "chore: ignore run files")
        self.git(repo, "push", "-q", "origin", "main")
        path = self.tmp / "wt-tracked"
        self.git(repo, "worktree", "add", "-q", "-b", "feat/tracked", str(path), "main")
        run = path / ".specs" / "features" / "x"
        run.mkdir(parents=True)
        (run / "plan.md").write_text("the plan\n")
        self.git(path, "add", ".")
        self.git(path, "commit", "-q", "-m", "feat: x")
        self.git(repo, "merge", "-q", "--no-ff", "-m", "Merged in feat/tracked", "feat/tracked")
        self.git(repo, "push", "-q", "origin", "main")
        self.git(repo, "fetch", "-q", "origin")
        (run / "run.yaml").write_text("schema: 1\n")
        self.docker_ps.write_text(f"c9\tqa-tracked\t{path}\n")

        # The row is listed with its run folder; removing it takes the tree with the tracked plan, the
        # ignored run file and the container, and the command succeeds (the run folder is not deleted
        # by hand before git removes the tree, which left a half-removed worktree and exit 1).
        proc = self.worktrees("--repo", str(repo))
        self.assertRegex(proc.stdout, r"run folders?: 1")
        proc = self.worktrees("--repo", str(repo), "--remove", stdin="y\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(path.exists())
        self.assertEqual([c for c in self.docker_calls() if c.startswith("rm")], ["rm -f c9"])

    def test_worktrees_nothing_removable_exits_1_bad_repo_exits_2(self):
        repo = self.repo_with_worktrees()
        for name in ("merged", "merged-run"):
            self.git(repo, "worktree", "remove", str(self.trees[name]))
        for args, stdin in (([], None), (["--remove"], "y\n")):
            with self.subTest(args=args):
                proc = self.worktrees("--repo", str(repo), *args, stdin=stdin)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("nothing to remove", proc.stdout + proc.stderr)
        for name in ("dirty", "untracked", "unmerged", "fresh"):
            self.assertTrue(self.trees[name].is_dir(), name)

        plain = self.tmp / "not-a-repo"
        plain.mkdir()
        for path in (plain, self.tmp / "missing"):
            with self.subTest(path=path.name):
                proc = self.worktrees("--repo", str(path))
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("not a git repository", proc.stderr)
