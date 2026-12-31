#!/usr/bin/env python3
"""anyjetson job: put a whole farm on one project.

  job map   the same prompt over many inputs, in parallel, with an optional
            combining step at the end
  job edit  many units editing one code repository without edit conflicts
  job plan  ask the model to draft the task list for `job edit`

How `job edit` avoids conflicts (docs/jobs.md has the long version):

  1. Claims.   Each task names the files it may change. Two tasks that claim
               the same file never run at the same time.
  2. Patches.  A unit never writes to the repository. It returns its edits and
               this coordinator, the only writer, applies them one at a time.
  3. Reruns.   If a file a task only read was changed while it worked, its
               patch is thrown away and the task runs again on the new text.
  4. Fragments. Files everyone would touch (a changelog, an index) are built
               here from one small fragment per task.
  5. Tests.    With a test command, each patch is tested as it lands; a failing
               patch is undone and the task retried with the failure shown.

Standard library only, Python 3.8+. Runs on the head, or on any machine that
can reach the farm address (--url and --key).

Copyright 2026 John Cherbini. Licensed under the Apache License, Version 2.0.
"""
import argparse
import concurrent.futures as cf
import fnmatch
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

EDIT_RULES = """Reply with edits only, in exactly this form, one block per change:

FILE: path/to/file
<<<<<<< SEARCH
text copied exactly from the file, enough lines to appear only once
=======
the text that replaces it
>>>>>>> REPLACE

Rules:
- Edit only these files: {files}
- SEARCH must match the current file text exactly, including spaces.
- To create a new file, or fill an empty one, leave SEARCH empty.
- Several blocks for one file are fine. No commentary outside the blocks."""

BLOCK_RE = re.compile(
    r"^FILE:[ \t]*(?P<path>[^\n]+?)[ \t]*\n(?:```[^\n]*\n)?<<<<<<< SEARCH[ \t]*\n(?P<search>.*?)^=======[ \t]*\n"
    r"(?P<replace>.*?)^>>>>>>> REPLACE[ \t]*$", re.M | re.S)


class JobError(Exception):
    pass


# ---- the farm, as a client sees it ----------------------------------------------------
class Farm:
    def __init__(self, url, key, model=None, timeout=1800):
        self.url, self.key, self.model, self.timeout = url.rstrip("/"), key, model or "auto", timeout
        if self.url.endswith("/v1"):
            self.url = self.url[:-3]

    def _call(self, path, body=None, timeout=None):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
            return json.load(r)

    def slots(self):
        """How many requests the farm can work on at once."""
        try:
            nodes = self._call("/cluster", timeout=10)["nodes"]
            return max(1, sum(int(n.get("slots") or 1) for n in nodes if n["healthy"] and n.get("kind") != "rpc"))
        except (OSError, ValueError, KeyError):
            return 1                      # a single llama-server, not a gateway

    def chat(self, prompt, system=None, max_tokens=4096, temperature=0.2):
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        body = {"model": self.model, "messages": messages, "stream": False, "max_tokens": max_tokens,
                "temperature": temperature, "chat_template_kwargs": {"enable_thinking": False}}
        last = None
        for attempt in range(3):
            try:
                d = self._call("/v1/chat/completions", body)
                return (d["choices"][0]["message"].get("content") or "").strip()
            except urllib.error.HTTPError as e:
                last = "HTTP %d: %s" % (e.code, e.read().decode(errors="replace")[:200])
                if e.code < 500:
                    break
            except (OSError, ValueError, KeyError) as e:
                last = str(e)
            time.sleep(2 * (attempt + 1))
        raise JobError("the farm did not answer: %s" % last)


# ---- job map ---------------------------------------------------------------------------
def load_inputs(src):
    """A folder (one input per file) or a .jsonl file with {"id", "text"} lines."""
    items = []
    if os.path.isdir(src):
        for name in sorted(os.listdir(src)):
            path = os.path.join(src, name)
            if os.path.isfile(path) and not name.startswith("."):
                with open(path, errors="replace") as f:
                    items.append((name, f.read()))
    else:
        with open(src) as f:
            for i, line in enumerate(l for l in f if l.strip()):
                d = json.loads(line)
                items.append((str(d.get("id", i + 1)), d["text"]))
    if not items:
        raise JobError("no inputs found in %s" % src)
    return items


def safe_name(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)[:120] or "item"


def run_map(farm, prompt, items, out_dir, reduce_prompt=None, concurrency=None, max_tokens=2048, log=print):
    os.makedirs(out_dir, exist_ok=True)
    workers = concurrency or farm.slots()
    todo = [(n, t) for n, t in items if not os.path.exists(os.path.join(out_dir, safe_name(n) + ".out.md"))]
    log("%d input(s), %d already done, %d unit(s) at a time" % (len(items), len(items) - len(todo), workers))
    failed = []

    def one(item):
        name, text = item
        out = farm.chat(prompt.replace("{name}", name).replace("{input}", text), max_tokens=max_tokens)
        tmp = os.path.join(out_dir, safe_name(name) + ".part")
        with open(tmp, "w") as f:
            f.write(out + "\n")
        os.replace(tmp, os.path.join(out_dir, safe_name(name) + ".out.md"))
        return name

    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(one, it): it[0] for it in todo}
        for fut in cf.as_completed(futures):
            try:
                log("done  %s" % fut.result())
            except JobError as e:
                failed.append(futures[fut])
                log("FAIL  %s: %s" % (futures[fut], e))
    if reduce_prompt and not failed:
        parts = []
        for name, _ in items:
            with open(os.path.join(out_dir, safe_name(name) + ".out.md")) as f:
                parts.append("## %s\n%s" % (name, f.read().strip()))
        # Combine in rounds so no single request outgrows a node's context.
        budget, rounds = 24000, 0
        while len(parts) > 1:
            groups, cur, size = [], [], 0
            for p in parts:
                if cur and size + len(p) > budget:
                    groups.append(cur)
                    cur, size = [], 0
                cur.append(p)
                size += len(p)
            groups.append(cur)
            rounds += 1
            log("combining: round %d, %d request(s)" % (rounds, len(groups)))
            with cf.ThreadPoolExecutor(max_workers=workers) as pool:
                parts = list(pool.map(lambda g: farm.chat(reduce_prompt.replace("{outputs}", "\n\n".join(g)),
                                                          max_tokens=max_tokens), groups))
            if len(groups) == 1:
                break
        with open(os.path.join(out_dir, "_combined.md"), "w") as f:
            f.write(parts[0] + "\n")
        log("combined result: %s" % os.path.join(out_dir, "_combined.md"))
    return failed


# ---- job edit: edit blocks -------------------------------------------------------------
def parse_edits(text):
    edits = [(m.group("path").strip().strip("`"), m.group("search"), m.group("replace")) for m in BLOCK_RE.finditer(text)]
    if not edits:
        raise JobError("the reply had no edit blocks in the required FILE / SEARCH / REPLACE form")
    return edits


def apply_edits(contents, edits, allowed):
    """contents: {path: text or None}. Returns the new contents; never touches disk."""
    new = dict(contents)
    for path, search, replace in edits:
        path = os.path.normpath(path)
        if path not in allowed:
            raise JobError("it edited %s, which this task did not claim (claimed: %s)" % (path, ", ".join(sorted(allowed))))
        cur = new.get(path)
        if search.strip() == "":
            if cur is not None and cur.strip() != "":
                raise JobError("empty SEARCH is only for a new or empty file, and %s has content" % path)
            new[path] = replace
            continue
        if cur is None:
            raise JobError("%s does not exist yet; create it with an empty SEARCH" % path)
        hits = cur.count(search)
        if hits == 0 and cur.count(search.rstrip("\n")) == 1:
            search, replace = search.rstrip("\n"), replace.rstrip("\n")
            hits = 1
        if hits != 1:
            raise JobError("a SEARCH block for %s matched %d times; it must match exactly once" % (path, hits))
        new[path] = cur.replace(search, replace, 1)
    return new


# ---- job edit: the coordinator ---------------------------------------------------------
def git(repo, *args, check=True):
    r = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise JobError("git %s failed: %s" % (" ".join(args), (r.stderr or r.stdout).strip()[:300]))
    return r.stdout


def read_file(repo, path):
    try:
        with open(os.path.join(repo, path), errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return None


def digest(text):
    return None if text is None else hashlib.sha1(text.encode(errors="replace")).hexdigest()


def check_spec(repo, spec):
    tasks = spec.get("tasks") or []
    if not tasks:
        raise JobError("the job file has no tasks")
    seen = set()
    for t in tasks:
        if not t.get("id") or not t.get("instruction") or not t.get("files"):
            raise JobError("every task needs an id, an instruction and the files it may change")
        if t["id"] in seen:
            raise JobError("duplicate task id %s" % t["id"])
        seen.add(t["id"])
        for group in ("files", "read"):
            t[group] = [os.path.normpath(p) for p in t.get(group) or []]
            for p in t[group]:
                if os.path.isabs(p) or p.startswith(".."):
                    raise JobError("task %s: %s is outside the repository" % (t["id"], p))
    shared = [a["target"] for a in spec.get("assemble") or []]
    for t in tasks:
        clash = set(t["files"]) & set(os.path.normpath(s) for s in shared)
        if clash:
            raise JobError("task %s claims %s, which is assembled from fragments; have it write a fragment instead"
                           % (t["id"], ", ".join(clash)))
    return tasks


def build_prompt(task, contents, feedback):
    parts = ["You are one of several units editing the same code repository. Do only this task.\n\nTASK: "
             + task["instruction"].strip()]
    for path in task["files"]:
        text = contents.get(path)
        parts.append("=== %s (you may edit this) ===\n%s" % (path, "(does not exist yet)" if text is None else text))
    for path in task["read"]:
        if path not in task["files"]:
            text = contents.get(path)
            parts.append("=== %s (read only) ===\n%s" % (path, "(does not exist)" if text is None else text))
    if feedback:
        parts.append("YOUR PREVIOUS ATTEMPT WAS REJECTED:\n%s\nFix that and reply again in full." % feedback)
    parts.append(EDIT_RULES.replace("{files}", ", ".join(task["files"])))
    return "\n\n".join(parts)


def assemble(repo, rules):
    """Builds shared files from fragments. Returns the paths it wrote."""
    written = []
    for rule in rules or []:
        frags = sorted(glob.glob(os.path.join(repo, rule["fragments"])))
        body = rule.get("header") or ""
        for frag in frags:
            with open(frag, errors="replace") as f:
                body += f.read().rstrip("\n") + "\n" + (rule.get("separator") or "")
        target = os.path.join(repo, rule["target"])
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w") as f:
            f.write(body)
        written.append(rule["target"])
    return written


def run_edit(farm, repo, spec, concurrency=None, max_attempts=3, branch=None, log=print, max_tokens=4096):
    repo = os.path.abspath(repo)
    tasks = check_spec(repo, spec)
    if git(repo, "status", "--porcelain").strip():
        raise JobError("the repository has uncommitted changes; commit or stash them first")
    branch = branch or "anyjetson/job-%s" % time.strftime("%Y%m%d-%H%M%S")
    git(repo, "checkout", "-q", "-b", branch)
    test_cmd = spec.get("test")
    workers = concurrency or farm.slots()
    log("%d task(s), %d unit(s) at a time, branch %s%s" % (len(tasks), workers, branch,
                                                         ", tested with: " + test_cmd if test_cmd else ""))

    pending = list(tasks)
    attempts = {t["id"]: 0 for t in tasks}
    stale_runs = {t["id"]: 0 for t in tasks}
    feedback = {}
    running = {}                     # future -> (task, snapshot digests)
    locked = set()                   # files claimed by running tasks
    done, failed = [], []
    stats = {"stale_reruns": 0, "rejected": 0, "test_failures": 0, "max_parallel": 0}

    def work(task, contents, fb):
        return farm.chat(build_prompt(task, contents, fb), max_tokens=max_tokens)

    def retry_or_fail(task, reason):
        attempts[task["id"]] += 1
        if attempts[task["id"]] >= max_attempts:
            failed.append((task["id"], reason))
            log("FAIL  %s after %d attempts: %s" % (task["id"], max_attempts, reason))
        else:
            feedback[task["id"]] = reason
            pending.append(task)
            log("retry %s: %s" % (task["id"], reason.splitlines()[0][:110]))

    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or running:
            # Start every waiting task whose claimed files are free.
            for task in list(pending):
                if len(running) >= workers:
                    break
                if set(task["files"]) & locked:
                    continue
                pending.remove(task)
                contents = {p: read_file(repo, p) for p in set(task["files"]) | set(task["read"])}
                fut = pool.submit(work, task, contents, feedback.get(task["id"]))
                running[fut] = (task, contents)
                locked |= set(task["files"])
            stats["max_parallel"] = max(stats["max_parallel"], len(running))
            if not running:
                if pending:
                    raise JobError("no task can start; check the claims in the job file")
                break
            finished, _ = cf.wait(list(running), return_when=cf.FIRST_COMPLETED)
            # From here on this thread is the only writer.
            for fut in finished:
                task, snap = running.pop(fut)
                locked -= set(task["files"])
                tid = task["id"]
                try:
                    reply = fut.result()
                except JobError as e:
                    retry_or_fail(task, str(e))
                    continue
                moved = [p for p in task["read"] if p not in task["files"] and digest(read_file(repo, p)) != digest(snap[p])]
                if moved and stale_runs[tid] < 2:
                    stale_runs[tid] += 1
                    stats["stale_reruns"] += 1
                    pending.insert(0, task)
                    log("rerun %s: %s changed while it worked" % (tid, ", ".join(moved)))
                    continue
                try:
                    new = apply_edits({p: read_file(repo, p) for p in task["files"]}, parse_edits(reply), set(task["files"]))
                except JobError as e:
                    stats["rejected"] += 1
                    retry_or_fail(task, str(e))
                    continue
                changed = [p for p in task["files"] if new.get(p) != read_file(repo, p)]
                if not changed:
                    stats["rejected"] += 1
                    retry_or_fail(task, "the edits changed nothing")
                    continue
                for p in changed:
                    full = os.path.join(repo, p)
                    os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
                    with open(full, "w") as f:
                        f.write(new[p])
                if test_cmd:
                    t = subprocess.run(test_cmd, shell=True, cwd=repo, capture_output=True, text=True)
                    if t.returncode != 0:
                        stats["test_failures"] += 1
                        git(repo, "checkout", "-q", "--", ".", check=False)
                        git(repo, "clean", "-qfd", check=False)
                        retry_or_fail(task, "the tests failed after your change:\n" + (t.stdout + t.stderr)[-1500:])
                        continue
                git(repo, "add", "-A")
                git(repo, "-c", "user.name=anyjetson", "-c", "user.email=anyjetson@localhost",
                    "commit", "-q", "-m", "anyjetson: %s\n\n%s" % (tid, task["instruction"].strip()[:500]))
                feedback.pop(tid, None)
                done.append(tid)
                log("merged %s (%s)" % (tid, ", ".join(changed)))
    built = assemble(repo, spec.get("assemble"))
    if built and git(repo, "status", "--porcelain").strip():
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=anyjetson", "-c", "user.email=anyjetson@localhost",
            "commit", "-q", "-m", "anyjetson: assemble %s" % ", ".join(built))
        log("assembled %s" % ", ".join(built))
    stats.update(merged=len(done), failed=len(failed), branch=branch)
    return stats, failed


# ---- job plan --------------------------------------------------------------------------
PLAN_RULES = """Split the goal into small independent tasks for parallel workers. Reply with JSON only:

{"tasks": [{"id": "short-id", "instruction": "what to do, with exact names to use",
            "files": ["files this task may change or create"], "read": ["files it only needs to read"]}]}

Rules:
- Give each file to as few tasks as possible; tasks that share no files run at the same time.
- Name functions, arguments and file names exactly, so separate workers agree without talking.
- Keep each task to one or two files."""


def run_plan(farm, repo, goal, patterns=None):
    files = [f for f in git(repo, "ls-files").splitlines() if not patterns or any(fnmatch.fnmatch(f, p) for p in patterns)]
    listing = "\n".join("%s (%d bytes)" % (f, os.path.getsize(os.path.join(repo, f))) for f in files[:400])
    reply = farm.chat("GOAL: %s\n\nFILES IN THE REPOSITORY:\n%s\n\n%s" % (goal, listing, PLAN_RULES), max_tokens=4096)
    m = re.search(r"\{.*\}", reply, re.S)
    if not m:
        raise JobError("the model did not return a task list")
    spec = json.loads(m.group(0))
    check_spec(repo, spec)
    return spec


# ---- command line ----------------------------------------------------------------------
def farm_from_args(a):
    url, key = a.url, a.key
    if not url or not key:
        etc = os.environ.get("ANYJETSON_ETC", "/etc/anyjetson")
        try:
            with open(os.path.join(etc, "gateway.json")) as f:
                cfg = json.load(f)
            url, key = url or "http://127.0.0.1:%s" % cfg.get("port", 8900), key or cfg["cluster_key"]
        except PermissionError:
            sys.exit("Run this with sudo on the head, or pass --url and --key.")
        except FileNotFoundError:
            sys.exit("Not on a head. Pass --url http://HEAD:8900 and --key FARM_KEY.")
    return Farm(url, key, a.model)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="anyjetson job", description="Put the whole farm on one project.")
    ap.add_argument("--url", help="farm address, e.g. http://100.x.y.z:8900 (default: this head)")
    ap.add_argument("--key", help="farm API key (default: read from this head)")
    ap.add_argument("--model", help="model to ask for (default: auto, any free node)")
    ap.add_argument("--concurrency", type=int, help="requests at once (default: the farm's free slots)")
    sub = ap.add_subparsers(dest="cmd")
    m = sub.add_parser("map", help="one prompt over many inputs")
    m.add_argument("--prompt-file", required=True, help="prompt text; {input} and {name} are filled in")
    m.add_argument("--inputs", required=True, help="a folder of files, or a .jsonl of {id, text}")
    m.add_argument("--out", required=True)
    m.add_argument("--reduce-prompt-file", help="combining prompt; {outputs} is filled in")
    m.add_argument("--max-tokens", type=int, default=2048)
    e = sub.add_parser("edit", help="many units editing one repository")
    e.add_argument("--repo", required=True)
    e.add_argument("--tasks", required=True, help="job file (JSON); see docs/jobs.md")
    e.add_argument("--attempts", type=int, default=3)
    p = sub.add_parser("plan", help="draft a job file for `edit`")
    p.add_argument("--repo", required=True)
    p.add_argument("--goal", required=True)
    p.add_argument("--only", action="append", help="glob of files to show the planner (repeatable)")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    farm = farm_from_args(a)
    try:
        if a.cmd == "map":
            reduce_prompt = open(a.reduce_prompt_file).read() if a.reduce_prompt_file else None
            failed = run_map(farm, open(a.prompt_file).read(), load_inputs(a.inputs), a.out, reduce_prompt,
                             a.concurrency, a.max_tokens)
            return 1 if failed else 0
        if a.cmd == "plan":
            print(json.dumps(run_plan(farm, a.repo, a.goal, a.only), indent=1))
            return 0
        with open(a.tasks) as f:
            spec = json.load(f)
        stats, failed = run_edit(farm, a.repo, spec, a.concurrency, a.attempts)
        print("\n%(merged)d merged, %(failed)d failed, on branch %(branch)s" % stats)
        print("most at once: %(max_parallel)d; reruns after a read file changed: %(stale_reruns)d; "
              "rejected patches: %(rejected)d; test failures: %(test_failures)d" % stats)
        return 1 if failed else 0
    except JobError as e:
        sys.exit("ERROR: %s" % e)


if __name__ == "__main__":
    sys.exit(main())
