#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Hermetic event-stream acceptance of the AWX Execution Environment variant.

Reproduces how AWX runs a job, without AWX: the controller packs the private data
directory (`ansible-runner transmit`), the job pod runs `ansible-runner worker` on that
stream, and the controller turns the returned stream into job events
(`ansible-runner process`). Checks event fidelity (types, counters, UUIDs, stdout, host
summaries, status and rc), that a project ansible.cfg cannot replace the event callback,
and that no_log results never leave the worker: a canary value assembled at run time
(never written literally in any file) must be absent from the raw worker stream and from
every processed artifact, while a visible control value must be present in both, which
proves the search would see a leak. No network, no AWX, no target hosts.
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

CANARY = "awx-ee-" + "nolog-" + "canary"
CONTROL = "awx-ee-" + "visible-" + "control"
CENSORED = "the output has been hidden due to the fact that 'no_log: true' was specified for this result"

# Settings a consumer project may carry: a stdout callback that is not the event callback
# (and is no longer shipped by community.general), smart gathering and a jsonfile fact
# cache relative to the project, as AWX projects commonly do.
ANSIBLE_CFG = """[defaults]
stdout_callback = yaml
gathering = smart
fact_caching = jsonfile
fact_caching_connection = .ansible/facts
retry_files_enabled = False
interpreter_python = auto_silent
[ssh_connection]
pipelining = True
"""

# The canary is only assembled by Jinja at run time.
SITE = """- name: AWX EE event acceptance
  hosts: all
  gather_facts: true
  vars:
    marker: "{{ 'awx-ee-' ~ 'nolog-' ~ 'canary' }}"
    control: "{{ 'awx-ee-' ~ 'visible-' ~ 'control' }}"
  tasks:
    - name: visible result
      ansible.builtin.debug:
        msg: "{{ control }}"
    - name: changed command
      ansible.builtin.command: git --version
      changed_when: true
    - name: no_log debug
      ansible.builtin.debug:
        msg: "{{ marker }}"
      no_log: true
    - name: no_log command
      ansible.builtin.command: echo "{{ marker }}"
      no_log: true
    - name: no_log loop
      ansible.builtin.set_fact:
        hidden: "{{ marker }}-{{ item }}"
      loop: [1, 2]
      no_log: true
    - name: no_log failure ignored
      ansible.builtin.command: sh -c 'echo "{{ marker }}" >&2; exit 3'
      no_log: true
      ignore_errors: true
    - name: delegated to the execution environment
      ansible.builtin.tempfile:
        state: directory
      delegate_to: localhost
      register: scratch
    - name: clean up
      ansible.builtin.file:
        path: "{{ scratch.path }}"
        state: absent
      delegate_to: localhost
    - name: skipped task
      ansible.builtin.debug:
        msg: never
      when: false
"""

FAIL = """- name: AWX EE failure acceptance
  hosts: all
  gather_facts: false
  tasks:
    - name: failing task
      ansible.builtin.command: sh -c 'exit 4'
"""

# AWX writes the inventory as an executable script that prints JSON.
INVENTORY = """#!/usr/bin/env python3
import json
print(json.dumps({"all": {"hosts": ["localhost"]},
                  "_meta": {"hostvars": {"localhost": {"ansible_connection": "local"}}}}))
"""


def fail(message):
    raise SystemExit(f"FAIL {message}")


def pipeline(work, playbook):
    """transmit | worker | process; returns (raw worker stream, processed artifacts dir)."""
    source = work / "controller"
    if not source.exists():
        (source / "project").mkdir(parents=True)
        (source / "inventory").mkdir()
        (source / "project/ansible.cfg").write_text(ANSIBLE_CFG)
        (source / "project/site.yml").write_text(SITE)
        (source / "project/fail.yml").write_text(FAIL)
        hosts = source / "inventory/hosts"
        hosts.write_text(INVENTORY)
        hosts.chmod(hosts.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    ident = Path(playbook).stem
    transmit = subprocess.run(["ansible-runner", "transmit", str(source), "-p", playbook, "--ident", ident],
                              capture_output=True, check=True)
    worker_dir = work / f"worker-{ident}"
    worker = subprocess.run(["ansible-runner", "worker", f"--private-data-dir={worker_dir}"],
                            input=transmit.stdout, capture_output=True)
    # The worker exits with the playbook's rc (a failed job is not a broken stream); the
    # job outcome is judged from the processed status, rc and events below.
    if not worker.stdout:
        fail(f"empty worker stream, rc={worker.returncode}: {worker.stderr.decode(errors='replace')[-2000:]}")
    processed = work / f"processed-{ident}"
    processed.mkdir()
    subprocess.run(["ansible-runner", "process", str(processed)], input=worker.stdout,
                   capture_output=True, check=False)
    # `process` writes the artifacts directly under <dir>/artifacts (no ident level).
    artifacts = processed / "artifacts"
    if (artifacts / ident / "status").is_file():
        artifacts = artifacts / ident
    if not (artifacts / "status").is_file():
        fail(f"no processed artifacts for {ident}: {sorted(p.name for p in processed.rglob('*'))[:20]}")
    return worker.stdout, artifacts


def events(artifacts):
    loaded = [json.loads(p.read_text()) for p in (artifacts / "job_events").glob("*.json")]
    loaded.sort(key=lambda e: e["counter"])
    if not loaded:
        fail("no job events")
    counters = [e["counter"] for e in loaded]
    if counters != list(range(counters[0], counters[0] + len(counters))):
        fail(f"event counters are not contiguous: {counters}")
    if len({e["uuid"] for e in loaded}) != len(loaded):
        fail("event UUIDs are not unique")
    return loaded


def tree_contains(root, needle):
    data = needle.encode()
    return [str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and data in p.read_bytes()]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)

        stream, artifacts = pipeline(work, "site.yml")
        status = (artifacts / "status").read_text().strip()
        rc = (artifacts / "rc").read_text().strip()
        stdout = (artifacts / "stdout").read_text(errors="replace")
        if status != "successful" or rc != "0":
            fail(f"site.yml status={status} rc={rc}\n{stdout[-3000:]}")
        loaded = events(artifacts)
        kinds = {e["event"] for e in loaded}
        required = {"playbook_on_start", "playbook_on_play_start", "playbook_on_task_start",
                    "runner_on_start", "runner_on_ok", "runner_on_skipped", "runner_on_failed",
                    "playbook_on_stats"}
        if not required <= kinds:
            fail(f"missing event types: {sorted(required - kinds)}")
        if not any(e.get("stdout") for e in loaded):
            fail("events carry no stdout")
        stats = next(e for e in loaded if e["event"] == "playbook_on_stats")["event_data"]
        for key, minimum in (("ok", 1), ("changed", 1), ("skipped", 1), ("ignored", 1)):
            if stats.get(key, {}).get("localhost", 0) < minimum:
                fail(f"host summary {key}={stats.get(key)}")
        if stats.get("failures", {}).get("localhost", 0) or stats.get("dark", {}).get("localhost", 0):
            fail(f"unexpected failures in host summary: {stats}")
        # no_log: every result of a no_log task is censored, never partially.
        hidden = [e for e in loaded if e["event"].startswith("runner_")
                  and e["event_data"].get("task", "").startswith("no_log")
                  and "res" in e["event_data"]]
        if not hidden:
            fail("no results of no_log tasks were seen")
        for event in hidden:
            res = event["event_data"]["res"]
            if res.get("censored") != CENSORED and not all(
                    r.get("censored") == CENSORED for r in res.get("results", [{}])):
                fail(f"no_log result not censored in {event['event']} of {event['event_data']['task']}: {res}")
        # Positive control first: the search sees a value that is meant to be visible.
        if CONTROL.encode() not in stream or CONTROL not in stdout:
            fail("visible control value missing from the worker stream or stdout")
        if CANARY.encode() in stream:
            fail("no_log value present in the raw worker stream")
        leaked = tree_contains(artifacts, CANARY)
        if leaked:
            fail(f"no_log value present in processed artifacts: {leaked}")
        if "Invalid callback" in stdout:
            fail("the project ansible.cfg replaced the event callback")
        print(f"PASS event stream: {len(loaded)} events, types {len(kinds)}, host summary {stats['ok']}")
        print("PASS no_log: censored results; canary absent from stream and artifacts (control present)")

        _, failed = pipeline(work, "fail.yml")
        status = (failed / "status").read_text().strip()
        rc = (failed / "rc").read_text().strip()
        loaded = events(failed)
        stats = next(e for e in loaded if e["event"] == "playbook_on_stats")["event_data"]
        if status != "failed" or rc == "0" or not any(e["event"] == "runner_on_failed" for e in loaded) \
                or stats.get("failures", {}).get("localhost") != 1:
            fail(f"failure not reported: status={status} rc={rc} stats={stats}")
        print(f"PASS failure path: status={status} rc={rc}")


if __name__ == "__main__":
    if os.environ.get("ANSIBLE_STDOUT_CALLBACK"):
        fail("run without ANSIBLE_STDOUT_CALLBACK: ansible-runner must select its own callback")
    sys.exit(main())
