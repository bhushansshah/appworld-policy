"""Todoist: the facts about to-dos that checks read (the checks are filed under the app whose action triggers their
policy, e.g. venmo.py; see __init__.py)."""

from munch import Munch


def todoist_facts(models, main_user):
    """My new to-dos: title, due date (a date, or None) and project name."""
    facts = Munch()
    user_id = models.start.todoist.User.find_one(email=main_user.email).id
    added, _, _ = models.changed_records("todoist.Task")
    facts.new_todos = [Munch(title=task.title, due_date=task.due_date.date() if task.due_date else None,
                             project_id=task.project_id) for task in added if task.user_id == user_id]
    for todo in facts.new_todos:
        todo.project = models.end.todoist.Project.by_id(todo.project_id).name
    return facts
