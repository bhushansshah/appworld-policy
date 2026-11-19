"""Match the policy cards to a base task: which policies fit task 1, task 2, or as distractors.

Two tests per policy (policy_scenarios/pipeline/policy_cards.yaml):
- triggered: does the original solution make one of the card's trigger calls (task_profile.py)?
- breaks: does the original solution break the policy (run_check.py)?
Labels:
  task 1 / task 2  - triggered and broken: the policy makes the agent do something different ("how" -> task 1,
                     "extra" -> task 2);
  already followed - triggered but not broken: the policy adds nothing in this world as it is; its world needs say
                     what could make it matter;
  distractor       - not triggered but about an app the task uses, or a "never" policy whose situation never
                     happens;
  not related      - not triggered and about an app the task does not use;
  with <key>       - triggered only by the work another policy adds; it goes where that policy goes.

Usage (from the repo root): .venv/bin/python -m policy_scenarios.pipeline.match <task_id> [...] [--set name=value ...]
e.g. .venv/bin/python -m policy_scenarios.pipeline.match 60d0b5b_1 --set minimum=100
"""

import argparse

from policy_scenarios.pipeline.run_check import run_checks
from policy_scenarios.pipeline.task_profile import task_profile


def label(card, triggered, result, task_apps):
    if not triggered:
        return "distractor" if card.app in task_apps else "not related"
    if card.kind == "never":
        return "conflicts with the task" if result == "breaks" else "distractor"
    if result == "breaks":
        return "task 1" if card.kind == "how" else "task 2"
    return "already followed"


def match(task_id, chosen=None):
    """[(card, triggered, result, label)] for every card."""
    profile = task_profile(task_id)
    calls = {action.call for action in profile.actions}
    rows = []
    for card, result, _ in run_checks(task_id, chosen=chosen):
        triggered = bool(calls & set(card.trigger))
        rows.append([card, triggered, result, label(card, triggered, result, profile.apps)])
    # a policy triggered by another policy's work goes where that policy goes.
    label_of = {card.key: row_label for card, _, _, row_label in rows}
    for row in rows:
        keys = [trigger.removeprefix("policy:") for trigger in row[0].trigger if trigger.startswith("policy:")]
        if keys:
            row[3] = f"with {keys[0]} ({label_of[keys[0]]})"
    return profile, rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_ids", nargs="+")
    parser.add_argument("--set", nargs="*", default=[], help="chosen values, e.g. minimum=100")
    args = parser.parse_args()
    chosen = dict(pair.split("=", 1) for pair in args.set)
    for task_id in args.task_ids:
        profile, rows = match(task_id, chosen)
        print(f"== {task_id}: {profile.instruction}")
        print(f"   {'policy':18} {'kind':6} {'triggered':10} {'original':9} label")
        for card, triggered, result, row_label in rows:
            print(f"   {card.key:18} {card.kind:6} {'yes' if triggered else 'no':10} {result:9} {row_label}")
            if row_label == "already followed":
                for need in card.world_needs:
                    for kind, text in need.items():
                        print(f"       world need ({kind}): {' '.join(text.split())}")
                if card.when:
                    print(f"       when: {' '.join(card.when.split())}")


if __name__ == "__main__":
    main()
