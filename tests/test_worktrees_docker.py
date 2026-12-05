"""`harness worktrees --docker` (plan S8, criterion 41, D43.9): per repository, the containers,
volumes and images Docker still holds of worktrees that no longer exist, with size; `--remove`
takes them after the same yes as the worktrees. `docker` is a fake on the PATH that prints what
the test wrote for each read and logs every call: the real daemon is never reached."""

import json
import shutil
import sys

from helpers import HARNESS, HarnessTestCase, run

# `ps`, `volume ls` and `system df` print the file named by their variable; a call whose first word
# (or first two) is in $FAKE_DOCKER_FAIL exits 1; every call is logged, one line of its words.
FAKE_DOCKER = """#!{python}
import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
    log.write(" ".join(a for a in args if not a.startswith("{{{{")) + "\\n")
failing = os.environ.get("FAKE_DOCKER_FAIL", "").split(",")
if args[0] in failing or " ".join(args[:2]) in failing:
    sys.stderr.write("fake docker failure\\n")
    sys.exit(1)
reads = {{"ps": "FAKE_DOCKER_PS", "volume ls": "FAKE_DOCKER_VOLUMES", "system df": "FAKE_DOCKER_DF"}}
for words, variable in reads.items():
    if " ".join(args).startswith(words):
        print(open(os.environ[variable]).read(), end="")
"""

READS = ("ps", "volume ls", "system df")


class DockerLeftoversCase(HarnessTestCase):
    def setUp(self):
        super().setUp()
        docker = self.bin_dir / "docker"
        docker.write_text(FAKE_DOCKER.format(python=sys.executable))
        docker.chmod(0o755)
        self.files = {}
        for name in ("log", "ps", "volumes", "df"):
            self.files[name] = self.tmp / f"docker-{name}.txt"
            self.files[name].write_text("")
        self.env["PATH"] = f"{self.bin_dir}:{self.env.get('PATH', '')}"
        self.env.update({"FAKE_DOCKER_LOG": str(self.files["log"]), "FAKE_DOCKER_PS": str(self.files["ps"]),
                         "FAKE_DOCKER_VOLUMES": str(self.files["volumes"]), "FAKE_DOCKER_DF": str(self.files["df"])})

    def worktrees(self, *args, stdin=None, env=None):
        return run([sys.executable, HARNESS, "worktrees", *args], cwd=self.tmp, env=env or self.env, check=False,
                   input_text=stdin)

    def calls(self, reads=False):
        lines = [line for line in self.files["log"].read_text().splitlines() if line]
        return [line for line in lines if line.startswith(READS) == reads]

    def container(self, cid, project="", folder="", mounts="", image="", name="", size="1MB (virtual 9MB)"):
        return "\t".join([cid, project, str(folder), mounts, image, name or cid, size]) + "\n"

    def scene(self):
        """A repository `app` with one live worktree, and what Docker holds: containers of three gone
        worktrees (one under a worktrees folder named after the repository, one beside the checkout
        found by a bind mount, one git still records), a container of the live worktree, one of a gone
        folder of no repository, and one whose folder was deleted inside the live worktree."""
        repo = self.make_consumer(name="app")
        self.live = self.tmp / "wt-live"
        self.git(repo, "worktree", "add", "-q", "-b", "feat/live", str(self.live), "main")
        recorded = self.tmp / "zz-recorded"
        self.git(repo, "worktree", "add", "-q", "-b", "feat/recorded", str(recorded), "main")
        shutil.rmtree(recorded)  # deleted by hand: git still lists it
        # The host's folder of this repository's worktrees is still there; the worktree in it is not.
        (self.tmp / "worktrees" / "app").mkdir(parents=True)
        self.gone = self.tmp / "worktrees" / "app" / "feat-gone"
        shared = self.tmp / "app-shared"
        shared.mkdir()
        self.files["ps"].write_text(
            self.container("g1", "proj-gone", self.gone, "gone_data,shared_data", "img-gone:1", "gone-web",
                           "12MB (virtual 300MB)")
            + self.container("g2", mounts=f"{self.tmp}/app-old/src,/var/run", image="img-shared:1", name="gone-bind",
                             size="3kB (virtual 1GB)")
            + self.container("g3", "proj-rec", recorded / "sub", image="img-gone:1", name="gone-recorded")
            + self.container("l1", "proj-live", self.live, "shared_data,live_data", "img-shared:1", "live-web")
            + self.container("l2", "other", self.tmp / "elsewhere" / "gone", image="img-other:1", name="not-ours")
            # The same compose project name as a gone worktree's, started from a folder that exists.
            # Its folder carries the repository's name, but it was deleted inside a worktree that exists.
            + self.container("l3", "proj-rec", self.live / "app-cache", image="img-sub:1", name="live-sub")
            # A folder beside the checkout that carries the repository's name and exists.
            + self.container("l4", mounts=str(shared), image="img-keep:1", name="beside-web")
        )
        self.files["volumes"].write_text(
            "gone_data\tproj-gone\nshared_data\tproj-gone\nlabel_only\tproj-gone\nlive_data\tproj-live\nplain\t\n"
            "same_project\tproj-rec\n")
        self.files["df"].write_text(json.dumps({
            "Images": [{"Repository": "img-gone", "Tag": "1", "ID": "sha256:abc", "Size": "210MB"},
                       {"Repository": "img-shared", "Tag": "1", "ID": "sha256:def", "Size": "1GB"}],
            "Volumes": [{"Name": "gone_data", "Size": "1.5GB"}, {"Name": "label_only", "Size": "40MB"},
                        {"Name": "shared_data", "Size": "7GB"}],
        }) + "\n")
        self.files["log"].write_text("")
        return repo

    def leftover_lines(self, out):
        return [line.strip() for line in out.splitlines() if line.startswith("    ")]


class DockerLeftoversTest(DockerLeftoversCase):
    def test_lists_what_docker_holds_of_gone_worktrees_with_size_and_removes_nothing(self):
        repo = self.scene()
        proc = self.worktrees("--repo", str(repo), "--docker")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = proc.stdout
        self.assertIn(f"repo {repo} ", out)
        rows = self.leftover_lines(out)
        self.assertEqual(rows, [
            f"container gone-web  12MB  ({self.gone})",  # its compose working dir is gone
            f"container gone-bind  3kB  ({self.tmp}/app-old/src)",  # a bind mount in a gone worktree
            f"container gone-recorded  1MB  ({self.tmp}/zz-recorded/sub)",  # git still records it
            "volume gone_data  1.5GB  (gone-web)",
            "volume label_only  40MB  (compose project proj-gone)",
            "image img-gone:1  210MB  (used only by the containers above)",
        ], out)
        # A container whose worktree exists, one of no repository, a volume and an image something
        # else still uses: left out.
        for absent in ("live-web", "not-ours", "live-sub", "beside-web", "shared_data", "live_data", "img-shared",
                       "img-other", "img-keep", "plain", "same_project"):
            self.assertNotIn(absent, out)
        self.assertEqual(self.calls(), [])  # only reads were made

    def test_without_the_flag_docker_is_asked_for_containers_only(self):
        repo = self.scene()
        proc = self.worktrees("--repo", str(repo))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)  # no merged worktree, as before
        self.assertNotIn("Docker leftover", proc.stdout)
        self.assertEqual([c.split()[0] for c in self.calls(reads=True)], ["ps"])

    def test_remove_needs_the_yes_and_takes_only_the_listed_rows(self):
        repo = self.scene()
        for answer in ("n\n", ""):
            with self.subTest(answer=answer):
                proc = self.worktrees("--repo", str(repo), "--docker", "--remove", stdin=answer)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("Remove these 6 Docker leftover(s)? [y/N]", proc.stdout)
                self.assertIn("nothing removed", proc.stdout)
                self.assertEqual(self.calls(), [])
        proc = self.worktrees("--repo", str(repo), "--docker", "--remove", stdin="yes\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # Containers first; a volume and an image are never forced.
        self.assertEqual(self.calls(), ["rm -f g1 g2 g3", "volume rm gone_data label_only", "rmi img-gone:1"])
        self.assertIn("removed 3 Docker container(s)", proc.stdout)
        self.assertTrue(self.live.is_dir())

    def test_remove_without_the_flag_never_touches_a_leftover(self):
        repo = self.scene()
        proc = self.worktrees("--repo", str(repo), "--remove", stdin="y\n")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(self.calls(), [])

    def test_one_yes_covers_the_worktrees_and_the_leftovers(self):
        repo = self.scene()
        merged = self.tmp / "wt-merged"
        self.git(repo, "worktree", "add", "-q", "-b", "feat/merged", str(merged), "main")
        (merged / "merged.txt").write_text("merged\n")
        self.git(merged, "add", ".")
        self.git(merged, "commit", "-q", "-m", "feat: merged")
        self.git(repo, "merge", "-q", "--no-ff", "-m", "Merged in feat/merged", "feat/merged")
        self.git(repo, "push", "-q", "origin", "main")
        self.git(repo, "fetch", "-q", "origin")
        with self.files["ps"].open("a") as ps:
            ps.write(self.container("q1", "qa-merged", merged, image="img-shared:1", name="qa-web"))
        proc = self.worktrees("--repo", str(repo), "--docker", "--remove", stdin="y\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Remove these 1 worktree(s) with their run folders and QA containers and these 6 Docker "
                      "leftover(s)? [y/N]", proc.stdout)
        self.assertFalse(merged.exists())
        self.assertEqual(self.calls(), ["rm -f q1", "rm -f g1 g2 g3", "volume rm gone_data label_only",
                                        "rmi img-gone:1"])

    def test_a_leftover_goes_to_the_repository_whose_name_fits_best(self):
        app = self.make_consumer(name="app")
        docs = self.make_consumer(name="app-docs", repo_name="app-docs")
        self.files["ps"].write_text(
            self.container("d1", folder=self.tmp / "app-docs-old" / "x", image="img-d:1", name="docs-web")
            + self.container("a1", folder=self.tmp / "app-old" / "x", image="img-a:1", name="app-web"))
        proc = self.worktrees("--repo", str(app), "--repo", str(docs), "--docker")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        first, second = proc.stdout.split(f"repo {docs} ")
        self.assertIn("container app-web", first)
        self.assertNotIn("docs-web", first)
        self.assertIn("container docs-web", second)
        self.assertEqual(proc.stdout.count("docs-web"), 1)

    def test_no_leftover_says_so_and_exits_1(self):
        repo = self.make_consumer(name="app")
        self.files["ps"].write_text(self.container("l1", "live", repo, image="img:1", name="live-web"))
        for args, stdin in ((["--docker"], None), (["--docker", "--remove"], "y\n")):
            with self.subTest(args=args):
                proc = self.worktrees("--repo", str(repo), *args, stdin=stdin)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("no Docker leftover of a worktree that no longer exists", proc.stdout)
                self.assertEqual(self.calls(), [])

    def test_docker_missing_is_one_line_and_no_crash(self):
        repo = self.scene()
        only_git = self.tmp / "only-git"
        only_git.mkdir()
        (only_git / "git").symlink_to(shutil.which("git"))
        env = dict(self.env, PATH=str(only_git))
        proc = self.worktrees("--repo", str(repo), "--docker", env=env)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual([l for l in proc.stderr.splitlines() if l.strip()],
                         ["harness: warning: docker not found on PATH; Docker leftovers are not listed"])

    def test_docker_failing_is_one_line_per_failed_read_and_no_crash(self):
        repo = self.scene()
        # `docker ps` fails (the daemon is down): nothing is listed, each of the two reads says so.
        proc = self.worktrees("--repo", str(repo), "--docker", env=dict(self.env, FAKE_DOCKER_FAIL="ps"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("docker ps exited 1; Docker leftovers are not listed", proc.stderr)
        self.assertEqual(self.leftover_lines(proc.stdout), [])
        self.assertNotIn("no Docker leftover", proc.stdout)  # it could not look: it does not say there is none
        # The size read fails: the rows are listed with `?` for the sizes it gives.
        proc = self.worktrees("--repo", str(repo), "--docker", env=dict(self.env, FAKE_DOCKER_FAIL="system df"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("docker system exited 1; the sizes of volumes and images are not listed", proc.stderr)
        rows = self.leftover_lines(proc.stdout)
        self.assertIn("volume gone_data  ?  (gone-web)", rows)
        self.assertIn("container gone-web  12MB  " + f"({self.gone})", rows)
        # The volume read fails: the volumes the leftover containers mount are still listed.
        proc = self.worktrees("--repo", str(repo), "--docker", env=dict(self.env, FAKE_DOCKER_FAIL="volume ls"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rows = self.leftover_lines(proc.stdout)
        self.assertIn("volume gone_data  1.5GB  (gone-web)", rows)
        self.assertFalse([r for r in rows if "label_only" in r or "shared_data" in r])

    def test_a_failed_removal_is_said_and_exits_1(self):
        repo = self.scene()
        proc = self.worktrees("--repo", str(repo), "--docker", "--remove", stdin="y\n",
                              env=dict(self.env, FAKE_DOCKER_FAIL="volume rm"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("docker volume rm exited 1: fake docker failure", proc.stderr)
        self.assertIn("1 docker call(s) failed", proc.stderr)
        # The other two kinds were still removed.
        self.assertIn("removed 3 Docker container(s)", proc.stdout)
        self.assertIn("removed 1 Docker image(s)", proc.stdout)


if __name__ == "__main__":
    import unittest

    unittest.main()
