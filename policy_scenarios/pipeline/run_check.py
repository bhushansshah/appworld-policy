"""Run a base task's own correct solution, then run policy checks on the result: does the original solution already
follow each policy, break it, or never touch it?

For each policy card (policy_scenarios/pipeline/policy_cards.yaml) it fills in the check's inputs from the task's
roles (task_profile.py) and prints one of:
  breaks   - the original solution breaks the policy (a failed check), so the policy makes the agent do something
             different;
  follows  - the check passed: the original solution already follows it;
  no check - the check had nothing to look at (e.g. no one it covers was paid).

Usage (from the repo root): .venv/bin/python -m policy_scenarios.pipeline.run_check <task_id> [<key> ...]
  [--set name=value ...]   (default: all cards; --set gives the values a card lets the scenario choose)
e.g. .venv/bin/python -m policy_scenarios.pipeline.run_check 60d0b5b_1
"""

import argparse
import importlib
import os
import re
import shutil
from pathlib import Path

import yaml
from munch import Munch

from appworld import AppWorld
from appworld.apps.lib.models.db import get_db_home_path
from appworld.collections.models import ModelCollection, ModelCollectionPair
from appworld.common.path_store import path_store
from appworld.evaluator import TestTracker
from appworld.task import Task
from policy_scenarios.pipeline.task_profile import task_profile
from policy_scenarios.policies.file_system import file_facts
from policy_scenarios.policies.gmail import email_facts
from policy_scenarios.policies.phone import phone_facts
from policy_scenarios.policies.simple_note import note_facts
from policy_scenarios.policies.venmo import venmo_facts

CARDS_FILE = Path(__file__).resolve().parent / "policy_cards.yaml"
EXPERIMENT = "policy_pipeline"
# names a card's check may use that come from the run being graded (its state), not from the task's roles.
RUN_NAMES = {
    "paid_now": "{payment.receiver_id for payment in state.payments}",
    "amounts_paid_now": "{person: [payment.amount for payment in state.payments if payment.receiver_id == person] "
                        "for person in {payment.receiver_id for payment in state.payments}}",
}


def load_cards():
    with open(CARDS_FILE) as file:
        return [Munch(card) for card in yaml.safe_load(file)["policies"]]


def run_base_solution(task_id, prelude=""):
    """Run the task's own correct solution in a fresh world, after the prelude (wrappers.py's code, if any), and
    return the state before and after it (as the AppWorld evaluator builds them), the main user, and whether the
    original task's grader passes. A failed API call returns its error instead of stopping the run, as when AppWorld
    runs a compiled solution (e.g. 37a8675's solution tries each card until a payment goes through)."""
    output_directory = os.path.join(path_store.experiment_outputs, EXPERIMENT)
    shutil.rmtree(os.path.join(output_directory, "tasks", task_id), ignore_errors=True)
    with AppWorld(task_id=task_id, experiment_name=EXPERIMENT, ground_truth_mode="full",
                  raise_on_failure=False) as world:
        for code in (prelude, world.task.ground_truth.compiled_solution_code + "\nsolution(apis, requester)"):
            output = world.execute(code) if code else ""
            if "Execution failed" in output:
                raise RuntimeError(f"{task_id}: the solution failed:\n{output}")
        task_success = world.evaluate().success
    task = Task.load(task_id=task_id)
    end_db_home_path = get_db_home_path(storage_type="memory", type="task_output", task_id=task_id)
    models_end = ModelCollection.load(to_db_home_path=end_db_home_path,
                                      from_db_home_path=os.path.join(output_directory, "tasks", task_id, "dbs"),
                                      load_apps=task.allowed_apps)
    models = ModelCollectionPair(start_db_home_path=task.model_collection.from_db_home_path,
                                 start_model_collection=task.model_collection,
                                 end_db_home_path=end_db_home_path, end_model_collection=models_end)
    return models, models.start.admin.MainUser.find_one(**task.supervisor), task_success


def grading_state(models, main_user):
    """The facts the checks of the cards read (venmo, file system, phone, gmail, notes; the "Spending" note when
    there is one)."""
    state = Munch()
    state.update(venmo_facts(models, main_user))
    state.update(file_facts(models, main_user))
    state.update(phone_facts(models))
    state.update(email_facts(models))
    state.update(note_facts(models, main_user, titles=["Spending"]))
    return state


def owner_of(card, roles):
    """The Venmo user id of the card's owner: the first person of the owner's role; None for the user's own."""
    if not card.owner.startswith("a person in "):
        return None
    people = roles[card.owner.removeprefix("a person in ")]
    return people[0] if people else None


def card_roles(card, roles, chosen):
    """The task's roles, plus the card's owner and the chosen values (what the card's check is written with)."""
    return Munch(roles, **chosen, owner=owner_of(card, roles))


def wrapper_roles(roles, chosen):
    """The roles the wrappers read: the task's roles, the chosen values, and every card's owner (owners[key])."""
    return Munch(roles, **chosen, owners={card.key: owner_of(card, roles) for card in load_cards()})


def split_call(call, chosen):
    """A card's check (or general check), e.g. "venmo.check_payments_private(receiver_ids = [owner])": its module,
    function name and arguments, with the chosen values filled in."""
    module_name, function_name, arguments = re.fullmatch(r"(\w+)\.(\w+)\((.*)\)", " ".join(call.split())).groups()
    for name, value in chosen.items():
        arguments = arguments.replace("{" + name + "}", value)
    return module_name, function_name, arguments


def check_inputs(card, roles, chosen, state):
    """The check function and its inputs: the card's check read with card_roles and RUN_NAMES (e.g. who the run
    paid)."""
    module_name, function_name, arguments = split_call(card.check, chosen)
    function = getattr(importlib.import_module(f"policy_scenarios.policies.{module_name}"), function_name)
    names = card_roles(card, roles, chosen)
    names.update({name: eval(expression, {"state": state}) for name, expression in RUN_NAMES.items()})
    return function, eval(f"dict({arguments})", {}, names)


def run_checks(task_id, roles, keys=(), chosen=None, prelude=""):
    """Run the original solution once (after the prelude, if any), then each card's check on the result. Returns
    [(card, result, failures)] and whether the original task's grader passed."""
    models, main_user, task_success = run_base_solution(task_id, prelude)
    state = grading_state(models, main_user)
    results = []
    for card in load_cards():
        if keys and card.key not in keys:
            continue
        function, inputs = check_inputs(card, roles, chosen or {}, state)
        test = TestTracker()
        function(test, card.key, state, **inputs)
        result = "breaks" if test.failures else "follows" if test.passes else "no check"
        results.append((card, result, [failure["trace"].strip().splitlines()[-1:] for failure in test.failures]))
    return results, task_success


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_id")
    parser.add_argument("keys", nargs="*")
    parser.add_argument("--set", nargs="*", default=[], help="the values a card lets the scenario choose, as name=value")
    args = parser.parse_args()
    chosen = dict(pair.split("=", 1) for pair in args.set)
    results, task_success = run_checks(args.task_id, task_profile(args.task_id).roles, args.keys, chosen)
    print(f"== {args.task_id}: the original solution vs. each policy (original task passes: {task_success})")
    for card, result, failures in results:
        print(f"   {card.key:18} {result:9} ({card.kind})")
        for failure in failures:
            print(f"       {failure}")


if __name__ == "__main__":
    main()
