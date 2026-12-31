#!/usr/bin/env python3
"""Tests the job runner's coordinator with a scripted stand-in for the farm."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cluster"))
import jobs  # noqa: E402


def block(path, search, replace):
    return "FILE: %s\n<<<<<<< SEARCH\n%s=======\n%s>>>>>>> REPLACE\n" % (path, search, replace)


class ScriptedFarm:
    """Answers each prompt with responder(task_text, prompt); records how many ran at once."""

    def __init__(self, responder, slots=2, delay=0.25):
        self.responder, self._slots, self.delay = responder, slots, delay
        self.active, self.max_active, self.prompts = 0, 0, []
        self.lock = threading.Lock()
        self.claim_active, self.claim_max = {}, {}

    def slots(self):
        return self._slots

    def chat(self, prompt, **kw):
        task = (re.search(r"^TASK: (.*)$", prompt, re.M) or re.search(r"(.*)", prompt)).group(1)
        claimed = re.findall(r"^=== (\S+) \(you may edit this\) ===$", prompt, re.M)
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.prompts.append(prompt)
            for c in claimed:
                self.claim_active[c] = self.claim_active.get(c, 0) + 1
                self.claim_max[c] = max(self.claim_max.get(c, 0), self.claim_active[c])
        try:
            d = self.delay(task) if callable(self.delay) else self.delay
            time.sleep(d)
            return self.responder(task, prompt)
        finally:
            with self.lock:
                self.active -= 1
                for c in claimed:
                    self.claim_active[c] -= 1


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        self.write("a.py", "# module a\nVALUE = 1\n")
        self.write("b.py", "# module b\nNAME = 'b'\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "start")
        self.logs = []

    def write(self, path, text):
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)

    def read(self, path):
        with open(os.path.join(self.repo, path)) as f:
            return f.read()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo] + list(args), capture_output=True, text=True, check=True).stdout

    def run_edit(self, farm, spec, **kw):
        return jobs.run_edit(farm, self.repo, spec, log=self.logs.append, **kw)


class EditBlocks(unittest.TestCase):
    def test_parse_and_apply(self):
        reply = "Sure!\n```\n" + block("a.py", "VALUE = 1\n", "VALUE = 2\n") + "```\n" + block("new.py", "", "X = 1\n")
        edits = jobs.parse_edits(reply)
        out = jobs.apply_edits({"a.py": "# a\nVALUE = 1\n", "new.py": None}, edits, {"a.py", "new.py"})
        self.assertEqual(out, {"a.py": "# a\nVALUE = 2\n", "new.py": "X = 1\n"})

    def test_rejections(self):
        with self.assertRaisesRegex(jobs.JobError, "no edit blocks"):
            jobs.parse_edits("I changed the value to 2.")
        with self.assertRaisesRegex(jobs.JobError, "did not claim"):
            jobs.apply_edits({"a.py": "x\n"}, [("b.py", "x\n", "y\n")], {"a.py"})
        with self.assertRaisesRegex(jobs.JobError, "matched 0 times"):
            jobs.apply_edits({"a.py": "x\n"}, [("a.py", "zzz\n", "y\n")], {"a.py"})
        with self.assertRaisesRegex(jobs.JobError, "matched 2 times"):
            jobs.apply_edits({"a.py": "x\nx\n"}, [("a.py", "x\n", "y\n")], {"a.py"})
        with self.assertRaisesRegex(jobs.JobError, "has content"):
            jobs.apply_edits({"a.py": "x\n"}, [("a.py", "", "y\n")], {"a.py"})


class EditJobs(RepoCase):
    def test_disjoint_tasks_run_in_parallel_and_both_merge(self):
        farm = ScriptedFarm(lambda task, p: block("a.py", "VALUE = 1\n", "VALUE = 2\n") if "a.py" in task
                            else block("b.py", "NAME = 'b'\n", "NAME = 'bee'\n"))
        spec = {"tasks": [{"id": "t-a", "instruction": "bump a.py", "files": ["a.py"]},
                          {"id": "t-b", "instruction": "rename in b.py", "files": ["b.py"]}]}
        stats, failed = self.run_edit(farm, spec)
        self.assertEqual((failed, stats["merged"], stats["max_parallel"], farm.max_active), ([], 2, 2, 2))
        self.assertIn("VALUE = 2", self.read("a.py"))
        self.assertIn("'bee'", self.read("b.py"))
        log = self.git("log", "--format=%s")
        self.assertIn("anyjetson: t-a", log)
        self.assertIn("anyjetson: t-b", log)
        self.assertTrue(self.git("rev-parse", "--abbrev-ref", "HEAD").startswith("anyjetson/job-"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_tasks_claiming_one_file_never_overlap(self):
        def responder(task, prompt):
            return block("a.py", "# module a\n", "# module a\n# added by %s\n" % task.split()[-1])
        farm = ScriptedFarm(responder, slots=3)
        spec = {"tasks": [{"id": "t%d" % i, "instruction": "add a line as worker%d" % i, "files": ["a.py"]} for i in range(3)]}
        stats, failed = self.run_edit(farm, spec)
        self.assertEqual((failed, stats["merged"]), ([], 3))
        self.assertEqual(farm.claim_max["a.py"], 1)                    # never two units in the same file
        text = self.read("a.py")
        for i in range(3):
            self.assertIn("added by worker%d" % i, text)
        self.assertTrue(any("added by worker" in p.split("=== a.py")[1] for p in farm.prompts[1:]))   # later units saw earlier work

    def test_edit_outside_the_claim_is_rejected_then_fixed(self):
        def responder(task, prompt):
            if "REJECTED" in prompt:
                return block("a.py", "VALUE = 1\n", "VALUE = 5\n")
            return block("b.py", "NAME = 'b'\n", "NAME = 'hijacked'\n")
        farm = ScriptedFarm(responder)
        stats, failed = self.run_edit(farm, {"tasks": [{"id": "t1", "instruction": "set VALUE to 5", "files": ["a.py"], "read": ["b.py"]}]})
        self.assertEqual((failed, stats["rejected"], stats["merged"]), ([], 1, 1))
        self.assertIn("NAME = 'b'", self.read("b.py"))                 # the stray edit never reached the repo
        self.assertIn("did not claim", farm.prompts[1])

    def test_stale_read_triggers_a_rerun_on_fresh_text(self):
        def responder(task, prompt):
            if task.startswith("fast"):
                return block("a.py", "VALUE = 1\n", "VALUE = 42\n")
            seen = re.search(r"VALUE = (\d+)", prompt.split("=== a.py")[1]).group(1)
            return block("b.py", "NAME = 'b'\n", "NAME = 'b'\nCOPY = %s\n" % seen)
        farm = ScriptedFarm(responder, delay=lambda task: 0.1 if task.startswith("fast") else 0.6)
        spec = {"tasks": [{"id": "slow", "instruction": "slow: copy VALUE from a.py into b.py", "files": ["b.py"], "read": ["a.py"]},
                          {"id": "fast", "instruction": "fast: set VALUE to 42", "files": ["a.py"]}]}
        stats, failed = self.run_edit(farm, spec)
        self.assertEqual((failed, stats["stale_reruns"], stats["merged"]), ([], 1, 2))
        self.assertIn("COPY = 42", self.read("b.py"))                  # not the stale 1

    def test_failing_patch_is_undone_and_retried_with_the_error(self):
        def responder(task, prompt):
            return block("a.py", "VALUE = 1\n", "VALUE = 2\n" if "tests failed" in prompt else "VALUE = 3\n")
        farm = ScriptedFarm(responder)
        spec = {"test": "python3 -c \"import a; assert a.VALUE == 2, 'VALUE should be 2'\"",
                "tasks": [{"id": "t1", "instruction": "set VALUE so the test passes", "files": ["a.py"]}]}
        stats, failed = self.run_edit(farm, spec)
        self.assertEqual((failed, stats["test_failures"], stats["merged"]), ([], 1, 1))
        self.assertIn("VALUE = 2", self.read("a.py"))
        self.assertIn("VALUE should be 2", farm.prompts[1])
        self.assertEqual(self.git("log", "--format=%s").count("anyjetson: t1"), 1)   # the bad patch left no commit

    def test_shared_file_is_assembled_from_fragments(self):
        farm = ScriptedFarm(lambda task, p: block("changes/%s.md" % task.split()[-1], "", "- did %s\n" % task.split()[-1]))
        spec = {"assemble": [{"target": "CHANGELOG.md", "fragments": "changes/*.md", "header": "# Changes\n\n"}],
                "tasks": [{"id": n, "instruction": "write a changelog fragment for %s" % n, "files": ["changes/%s.md" % n]}
                          for n in ("alpha", "bravo", "charlie")]}
        stats, failed = self.run_edit(farm, spec, concurrency=3)
        self.assertEqual((failed, stats["merged"], farm.max_active), ([], 3, 3))
        self.assertEqual(self.read("CHANGELOG.md"), "# Changes\n\n- did alpha\n- did bravo\n- did charlie\n")
        self.assertIn("anyjetson: assemble CHANGELOG.md", self.git("log", "--format=%s"))
        bad = {"assemble": spec["assemble"], "tasks": [{"id": "x", "instruction": "edit it", "files": ["CHANGELOG.md"]}]}
        with self.assertRaisesRegex(jobs.JobError, "assembled from fragments"):
            jobs.check_spec(self.repo, bad)

    def test_a_task_that_never_works_fails_alone(self):
        farm = ScriptedFarm(lambda task, p: "I am unable to do that." if "hopeless" in task
                            else block("b.py", "NAME = 'b'\n", "NAME = 'ok'\n"), delay=0.05)
        spec = {"tasks": [{"id": "bad", "instruction": "hopeless task", "files": ["a.py"]},
                          {"id": "good", "instruction": "rename", "files": ["b.py"]}]}
        stats, failed = self.run_edit(farm, spec)
        self.assertEqual(([f[0] for f in failed], stats["merged"]), (["bad"], 1))
        self.assertEqual(self.read("a.py"), "# module a\nVALUE = 1\n")

    def test_refuses_a_dirty_repository_and_bad_paths(self):
        self.write("a.py", "# changed by hand\n")
        with self.assertRaisesRegex(jobs.JobError, "uncommitted"):
            self.run_edit(ScriptedFarm(lambda t, p: ""), {"tasks": [{"id": "t", "instruction": "x", "files": ["a.py"]}]})
        with self.assertRaisesRegex(jobs.JobError, "outside the repository"):
            jobs.check_spec(self.repo, {"tasks": [{"id": "t", "instruction": "x", "files": ["../etc/passwd"]}]})


class MapJobs(unittest.TestCase):
    def test_map_reduce_and_resume(self):
        tmp = tempfile.mkdtemp()
        inputs = os.path.join(tmp, "in")
        os.makedirs(inputs)
        for i in range(5):
            with open(os.path.join(inputs, "doc%d.txt" % i), "w") as f:
                f.write("text %d" % i)
        farm = ScriptedFarm(lambda task, p: "COMBINED:" + ",".join(sorted(re.findall(r"S\((text \d)\)", p))) if "Combine" in p
                            else "S(%s)" % p.split("::")[1], slots=2, delay=0.1)
        out = os.path.join(tmp, "out")
        failed = jobs.run_map(farm, "Summarise::{input}", jobs.load_inputs(inputs), out, "Combine these:\n{outputs}", log=lambda *_: None)
        self.assertEqual(failed, [])
        self.assertEqual(farm.max_active, 2)
        with open(os.path.join(out, "_combined.md")) as f:
            self.assertEqual(f.read().strip(), "COMBINED:text 0,text 1,text 2,text 3,text 4")
        calls = len(farm.prompts)
        jobs.run_map(farm, "Summarise::{input}", jobs.load_inputs(inputs), out, None, log=lambda *_: None)
        self.assertEqual(len(farm.prompts), calls)                     # everything was already done
        with open(os.path.join(tmp, "in.jsonl"), "w") as f:
            f.write(json.dumps({"id": "x", "text": "hello"}) + "\n")
        self.assertEqual(jobs.load_inputs(os.path.join(tmp, "in.jsonl")), [("x", "hello")])


if __name__ == "__main__":
    unittest.main(verbosity=1)
