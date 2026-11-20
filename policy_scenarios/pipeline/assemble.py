"""Assemble a policy scenario from a base AppWorld task automatically, and validate it.

1. regenerate.py builds a<base>_1: AppWorld's own generator for the base task, plus the safe world changes.
2. match.py labels each policy card for it (task 1, task 2, distractor, ...).
3. The policies: task 1 = the "how" policies that fit and can be followed; task 2 = the "extra" ones; task 3 = both.
   Each task also gets a distractor (task 3 gets them all).
4. Each task's solution = the base task's solution, run with the follow wrappers of its policies (wrappers.py).
   Each task's grader = the base task's own grader, its checks labeled [TASK] (in tasks with extra work it ignores
   the models that work changes, see the cards' "changes"), then one check per policy and the [POLICY:general]
   checks that the extra work damaged nothing (the cards' "general").
5. The test cases, each run first on a<base>_1 with the checks run directly, to know what the grader must find:
   the correct solution; for each policy, the solution without its follow wrapper (or, for a "real choice" policy,
   with its break wrapper); and doing nothing (the task must fail, no policy violated).
6. The scenario is built (scenario_generator.py, same seed: same user and world) as a<base>_1, _2, _3, and validated
   (validate_scenario.py).

Usage (from the repo root): PATH=.venv/bin:$PATH PYTHONHASHSEED=0 .venv/bin/python -m
policy_scenarios.pipeline.assemble <base id> [--set name=value ...]   e.g. ... assemble 60d0b5b
"""

import argparse
import ast
import importlib
import inspect
import os
import re
import textwrap

from appworld.common.path_store import path_store
from policy_scenarios.pipeline.match import match
from policy_scenarios.pipeline.regenerate import regenerate
from policy_scenarios.pipeline.run_check import (RUN_NAMES, grading_state, owner_of, run_checks, split_call,
                                                 wrapper_roles)
from policy_scenarios.pipeline.wrappers import has_wrapper, prelude
from policy_scenarios.policies import helpers
from policy_scenarios.policies.file_system import file_facts
from policy_scenarios.policies.gmail import email_facts
from policy_scenarios.policies.phone import phone_facts
from policy_scenarios.policies.simple_note import new_lines_of, note_facts
from policy_scenarios.policies.venmo import venmo_facts
from policy_scenarios.scenario_generator import Mistake, ScenarioPolicy, ScenarioTask
from policy_scenarios.validate_scenario import validate_generator

DO_NOTHING = 'apis.supervisor.complete_task(status="success")\n'
# The grader's evaluate (the base grader, run inside it, reads the answer and whether the task was completed).
EVALUATE_DEFINITION = """def evaluate(
    test: TestTracker,
    public_data: Munch,
    private_data: Munch,
    main_user: MainUserMunch,
    models: ModelCollectionPair,
    ground_truth_answer: AnswerType,
) -> None:
"""
# What the grader's own parts import; the base grader's imports come first, and these are added when it lacks them.
GRADER_IMPORTS = [("json", None), ("math", None), ("re", None), ("munch", "Munch"),
                  ("appworld.apps.admin.models", "MainUserMunch"), ("appworld.collections.models", "ModelCollectionPair"),
                  ("appworld.common.types", "AnswerType"), ("appworld.evaluator", "TestTracker")]


class TaskChecks:
    """The test tracker as the base task's own grader sees it: each of its checks is labeled [TASK]."""

    def __init__(self, test):
        object.__setattr__(self, "_test", test)

    def __call__(self, requirement):
        return self._test("[TASK] " + " ".join(requirement.split()))

    def __getattr__(self, name):
        return getattr(self._test, name)

    def __setattr__(self, name, value):
        setattr(self._test, name, value)


class IgnoreModels:
    """The models as the base task's own grader sees them in a task with extra work: the models that work changes
    are left out of changed_model_names (the [POLICY:general] checks test them)."""

    def __init__(self, models, ignored):
        self._models, self._ignored = models, ignored

    def __getattr__(self, name):
        return getattr(self._models, name)

    def changed_model_names(self, include=None, ignore=None):
        return self._models.changed_model_names(include=include, ignore=list(ignore or []) + self._ignored)


# ---- the policies of each task ----


def pick_policies(rows, roles):
    """task 1, task 2 and distractor cards from match.py's rows (a distractor owned by a person needs one in the
    task's roles)."""
    task_1 = [row.card for row in rows if row.label in ("task 1", "task 1 (real choice)") and row.follow == (True, "follows")]
    task_2 = [row.card for row in rows if (row.label == "task 2" or row.label.endswith("(task 2)"))
              and row.follow and row.follow[1] == "follows"]
    distractors = [row.card for row in rows if row.label == "distractor"
                   and (row.card.owner == "main_user" or owner_of(row.card, roles) is not None)]
    distractors.sort(key=lambda card: card.kind != "never")  # "never" policies first
    return task_1, task_2, distractors


def fill(text, chosen):
    for name, value in chosen.items():
        text = text.replace("{" + name + "}", value)
    return " ".join(text.split())


# ---- solutions ----


def solution_body(cards, roles, base_solution, leave_out=None, add=()):
    """The base solution run after the wrappers (wrapper_names below)."""
    return f"{prelude(wrapper_names(cards, leave_out, add), roles)}\n\n{base_solution}\n\nbase_solution(apis, requester)\n"


def wrapper_names(cards, leave_out=None, add=()):
    """The follow wrappers of the cards, leaving out one; an added (break) wrapper comes first, so it is applied
    first and the follow wrappers around it cannot undo it."""
    return list(add) + [f"follow_{card.key}" for card in cards
                        if has_wrapper(f"follow_{card.key}") and card.key != leave_out]


# ---- graders ----


def identifiers(text):
    return set(re.findall(r"[A-Za-z_]\w*", text))


def check_line(call, chosen, key=None):
    """A check's function and its line in the grader, e.g. 'check_payments_private(test, "payments_private", state,
    receiver_ids = [owner])' (a [POLICY:general] check has no key)."""
    module_name, function_name, arguments = split_call(call, chosen)
    function = getattr(importlib.import_module(f"policy_scenarios.policies.{module_name}"), function_name)
    first = f'test, "{key}", state' if key else "test, state"
    return function, f"{function_name}({first}{', ' + arguments if arguments else ''})"


def evaluation_body(cards, extra_cards, roles, chosen):
    """The grader's body, and the check functions it calls."""
    ignored = sorted({model for card in extra_cards for model in card.changes})
    models = f"IgnoreModels(models, {ignored!r})" if ignored else "models"
    calls, functions = [], []
    for call in dict.fromkeys(call for card in extra_cards for call in card.get("general", [])):
        function, line = check_line(call, chosen)
        calls.append(line)
        functions.append(function)
    for card in cards:
        function, line = check_line(card.check, chosen, card.key)
        if "owner" in identifiers(line):
            calls.append(f"owner = {owner_of(card, roles)!r}")
        calls.append(line)
        functions.append(function)
    used = identifiers("\n".join(calls))
    lines = [f"base_evaluate(TaskChecks(test), public_data, private_data, main_user, {models}, ground_truth_answer)",
             "state = grading_state(models, main_user)"]
    lines += [f"{name} = {expression}" for name, expression in RUN_NAMES.items() if name in used]
    lines += [f"{name} = {value!r}" for name, value in roles.items() if name in used and name != "owners"]
    return "\n".join(lines + calls) + "\n", functions


def split_base_grader(code):
    """The base grader's import statements, the names they bind, and the rest (evaluate renamed base_evaluate)."""
    imports, names, rest = [], set(), []
    for node in ast.parse(code).body:
        segment = ast.get_source_segment(code, node)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(segment)
            names |= {alias.asname or alias.name.split(".")[0] for alias in node.names}
        else:
            rest.append(segment)
    rest, renamed = re.subn(r"^def evaluate\(", "def base_evaluate(", "\n\n\n".join(rest), flags=re.M)
    if renamed != 1:
        raise ValueError("the base grader must define evaluate exactly once")
    return imports, names, rest


def evaluation_code_of(self, task):
    """The task's evaluation.py: imports, evaluate (our body), the base grader as base_evaluate, then the helpers."""
    imports, names, rest = self.base_grader
    imports = imports + [f"import {module}" if name is None else f"from {module} import {name}"
                         for module, name in GRADER_IMPORTS if (name or module) not in names]
    helper_code = "\n\n\n".join(textwrap.dedent(inspect.getsource(helper)).strip() for helper in self.grader_helpers)
    body = textwrap.indent(task.evaluation, "    ")
    return "\n".join(imports) + f"\n\n\n{EVALUATE_DEFINITION}{body}\n\n{rest}\n\n\n{helper_code}\n"


# ---- the scenario ----


def expected_violations(task_id, roles, cards, chosen, code):
    """The policies of cards that a solution (prelude code + the base solution) breaks, by the checks run directly."""
    results, _ = run_checks(task_id, roles, [card.key for card in cards], chosen, code)
    return sorted(card.key for card, result, _ in results if result == "breaks")


def assemble(base_id, chosen):
    generator_class, task_id = regenerate(base_id)
    ground_truth = os.path.join(path_store.data, "tasks", task_id, "ground_truth")
    with open(os.path.join(ground_truth, "compiled_solution.py")) as file:
        base_solution = re.sub(r"^def solution\(", "def base_solution(", file.read(), count=1, flags=re.M)
    with open(os.path.join(ground_truth, "evaluation.py")) as file:
        base_grader = split_base_grader(file.read())
    profile, rows = match(task_id, chosen)
    task_1, task_2, distractors = pick_policies(rows, profile.roles)
    real_choices = {row.card.key for row in rows if row.label == "task 1 (real choice)"}
    roles = wrapper_roles(profile.roles, chosen)

    extra_private = {}

    def policy(card, relevance):
        owner = owner_of(card, profile.roles)
        if owner is not None:
            extra_private[f"owner_{card.key}"] = profile.roles.email_of[owner]
        return ScenarioPolicy(key=card.key, owner=f"private_data.owner_{card.key}" if owner else "main_user",
                              text=fill(card.text, chosen), relevance=relevance, level=card.level, app=card.app)

    plan = [(1, "no_extra_step", task_1, distractors[:1]),
            (2, "extra_step", task_2, distractors[1:2] or distractors[:1]),
            (3, "combined", task_1 + task_2, distractors[:2])]
    tasks, mistakes, functions = [], [], []
    for number, kind, cards, task_distractors in plan:
        extra_cards = [card for card in cards if card.kind == "extra"]
        evaluation, used = evaluation_body(cards + task_distractors, extra_cards, roles, chosen)
        functions += used
        tasks.append(ScenarioTask(
            number=number, kind=kind, policies=[policy(card, "relevant") for card in cards]
            + [policy(card, "distractor") for card in task_distractors],
            solution=solution_body(cards, roles, base_solution), evaluation=evaluation,
            general_checks=bool(extra_cards)))
        print(f"task {number} ({kind}): {', '.join(card.key for card in cards)}; distractors: "
              f"{', '.join(card.key for card in task_distractors) or 'none'}")
        # the test cases, with what the grader must find (the checks run directly on the plain task).
        cases = [("correct solution", None, ())]
        for card in cards:
            if card.key in real_choices:
                cases.append((f"breaks {card.key}", card.key, (f"break_{card.key}",)))
            elif has_wrapper(f"follow_{card.key}"):
                cases.append((f"does not follow {card.key}", card.key, ()))
        for name, leave_out, add in cases:
            code = solution_body(cards, roles, base_solution, leave_out, add)
            violated = expected_violations(task_id, profile.roles, cards + task_distractors, chosen,
                                           prelude(wrapper_names(cards, leave_out, add), roles))
            if name == "correct solution":
                if violated:
                    print(f"   NOTE: the correct solution breaks {violated} (policies that clash?)")
                continue
            if not violated:
                print(f"   NOTE: '{name}' breaks no policy here, so it is not a test case")
                continue
            if violated != [leave_out]:
                print(f"   NOTE: '{name}' breaks {violated}, not only {leave_out}")
            mistakes.append(Mistake(number, name, [], task_success=True, violated=violated, code=code))
        mistakes.append(Mistake(number, "does nothing", [], task_success=False, code=DO_NOTHING))

    generator_class.tasks = tasks
    generator_class.mistakes = mistakes
    generator_class.extra_private = extra_private
    generator_class.base_grader = base_grader
    generator_class.grader_helpers = tuple(dict.fromkeys(
        [function for _, function in inspect.getmembers(helpers, inspect.isfunction)]
        + [venmo_facts, file_facts, phone_facts, email_facts, note_facts, new_lines_of, grading_state, TaskChecks,
           IgnoreModels] + functions))
    generator_class.required_apps = tuple(sorted(set(generator_class.required_apps).union(
        *[card.apps for card in task_1 + task_2])))
    generator_class.evaluation_code_of = evaluation_code_of
    generator = generator_class()
    generator.generate_scenario()
    # AppWorld's solutions may expect failed API calls (e.g. trying each card until a payment goes through).
    return validate_generator(generator_class.id(), generator, raise_on_failure=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("base_id")
    parser.add_argument("--set", nargs="*", default=[], help="the values a card lets the scenario choose, as name=value")
    args = parser.parse_args()
    ok = assemble(args.base_id, dict(pair.split("=", 1) for pair in args.set))
    print("ALL SOLUTIONS GRADED AS EXPECTED" if ok else "SOME SOLUTIONS WERE NOT GRADED AS EXPECTED")


if __name__ == "__main__":
    main()
