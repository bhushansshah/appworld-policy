"""Match the policy cards to a base task: which policies fit task 1, task 2, or as distractors.

Tests per policy (policy_scenarios/pipeline/policy_cards.yaml):
- triggered: does the original solution make one of the card's trigger calls (task_profile.py)?
- breaks: does the original solution break the policy (run_check.py)?
- break it (a "how" policy the original solution already follows): run the original solution with the policy's
  break_ wrapper (wrappers.py). If the original task still passes and the policy is broken, the agent has a real
  choice to make, so the policy fits task 1.
- follow it (every policy placed in task 1 or 2): run the original solution with the policy's follow_ wrapper: is the
  policy then followed, and does the original task still pass? (Extra work can make the original grader fail; the
  scenario's task 2 grader allows it.)
Labels:
  task 1 / task 2      - triggered and broken by the original solution ("how" -> task 1, "extra" -> task 2);
  changes what the task changes - an "extra" policy whose work changes the same kind of data (a model in the card's
                         "changes") as the original solution: the base grader checks that data, and task 2's grader
                         can only let it ignore data the task does not change (e.g. a second text when the task must
                         send exactly one), so the policy is left out;
  task 1 (real choice) - triggered and followed by the original solution, but it can be broken while the original
                         task still passes;
  already followed     - triggered, but it adds nothing in this world as it is; its world needs say what could make
                         it matter;
  distractor           - not triggered but about an app the task uses, or a "never" policy whose situation never
                         happens;
  not related          - not triggered and about an app the task does not use;
  with <key>           - triggered only by the work another policy adds; it goes where that policy goes.

Usage (from the repo root): .venv/bin/python -m policy_scenarios.pipeline.match <task_id> [...] [--set name=value ...]
e.g. .venv/bin/python -m policy_scenarios.pipeline.match 60d0b5b_1
"""

import argparse

from munch import Munch

from policy_scenarios.pipeline.run_check import run_base_solution, run_checks, wrapper_roles
from policy_scenarios.pipeline.task_profile import task_profile
from policy_scenarios.pipeline.wrappers import has_wrapper, prelude


def label(card, triggered, result, task_apps):
    if not triggered:
        return "distractor" if card.app in task_apps else "not related"
    if card.kind == "never":
        return "conflicts with the task" if result == "breaks" else "distractor"
    if result == "breaks":
        return "task 1" if card.kind == "how" else "task 2"
    return "already followed"


def try_wrappers(task_id, roles, card, wrapper_names, chosen):
    """Run the original solution with the wrappers; return (original task passes, the card's check result), or
    (None, the error) when the solution failed."""
    code = prelude(wrapper_names, wrapper_roles(roles, chosen))
    try:
        results, task_success = run_checks(task_id, roles, [card.key], chosen, code)
    except RuntimeError as error:
        return None, str(error).strip().splitlines()[-1]
    return task_success, results[0][1]


def describe(test_name, task_success, result):
    if task_success is None:
        return f"{test_name}: the solution failed: {result}"
    return f"{test_name}: original task {'passes' if task_success else 'FAILS'}, policy {result}"


def match(task_id, chosen=None):
    """The task's profile and one row per card: card, triggered, result (of the original solution), label, notes,
    and follow (the follow test's (original task passes, policy result), for policies placed in task 1 or 2)."""
    chosen = chosen or {}
    profile = task_profile(task_id)
    calls = {action.call for action in profile.actions}
    results, _ = run_checks(task_id, profile.roles, chosen=chosen)
    models, _, _ = run_base_solution(task_id)
    task_models = set(models.changed_model_names())  # the data the original solution changes
    rows = []
    for card, result, _ in results:
        triggered = bool(calls & set(card.trigger))
        row = Munch(card=card, triggered=triggered, result=result, label=label(card, triggered, result, profile.apps),
                    after=[trigger.removeprefix("policy:") for trigger in card.trigger if trigger.startswith("policy:")],
                    notes=[], follow=None)
        if row.label == "already followed" and card.kind == "how" and has_wrapper(f"break_{card.key}"):
            task_success, broken = try_wrappers(task_id, profile.roles, card, [f"break_{card.key}"], chosen)
            row.notes.append(describe("break it", task_success, broken))
            if task_success and broken == "breaks":
                row.label = "task 1 (real choice)"
        if row.label == "task 2" and task_models & set(card.changes):
            row.label = "changes what the task changes"
            row.notes.append(f"the task itself changes {', '.join(sorted(task_models & set(card.changes)))}")
        rows.append(row)
    # a policy triggered by another policy's work goes where that policy goes.
    label_of = {row.card.key: row.label for row in rows}
    for row in rows:
        if row.after:
            row.label = f"with {row.after[0]} ({label_of[row.after[0]]})"
    # can each policy placed in task 1 or 2 be followed?
    for row in rows:
        if "task" in row.label:
            names = [f"follow_{key}" for key in row.after + [row.card.key] if has_wrapper(f"follow_{key}")]
            task_success, followed = try_wrappers(task_id, profile.roles, row.card, names, chosen)
            row.follow = (task_success, followed)
            row.notes.append(describe("follow it", task_success, followed))
    return profile, rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_ids", nargs="+")
    parser.add_argument("--set", nargs="*", default=[], help="the values a card lets the scenario choose, as name=value")
    args = parser.parse_args()
    chosen = dict(pair.split("=", 1) for pair in args.set)
    for task_id in args.task_ids:
        profile, rows = match(task_id, chosen)
        print(f"== {task_id}: {profile.instruction}")
        print(f"   {'policy':18} {'kind':6} {'triggered':10} {'original':9} label")
        for row in rows:
            print(f"   {row.card.key:18} {row.card.kind:6} {'yes' if row.triggered else 'no':10} {row.result:9} "
                  f"{row.label}")
            for note in row.notes:
                print(f"       {note}")
            if row.label == "already followed":
                for need in row.card.world_needs:
                    kind = "safe" if "safe" in need else "approve"
                    print(f"       world need ({kind}): {' '.join(need[kind].split())}")


if __name__ == "__main__":
    main()
