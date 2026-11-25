"""Todoist: the facts about to-dos that checks read (the checks are filed under the app whose action triggers their
policy, e.g. venmo.py; see __init__.py)."""

from munch import Munch


def todoist_facts(models, main_user):
    """My new to-dos (title, due date as a date or None, project name) and the to-dos ticked off (id, title, project
    name, due date; also ones someone else made in a project I share, as only I act during a task). (One state at a time:
    models.start/end switch the shared model classes.)"""
    facts = Munch()
    user_id = models.start.todoist.User.find_one(email=main_user.email).id
    _, started, _ = models.changed_records("todoist.Task", updated_state="start")
    was_done = {task.id for task in started if task.is_completed}
    added, ended, _ = models.changed_records("todoist.Task")
    facts.new_todos = [Munch(title=task.title, due_date=task.due_date.date() if task.due_date else None,
                             project_id=task.project_id) for task in added if task.user_id == user_id]
    facts.ticked_todos = [Munch(id=task.id, title=task.title, project_id=task.project_id,
                                due_date=task.due_date.date() if task.due_date else None) for task in ended
                          if task.is_completed and task.id not in was_done]
    for todo in facts.new_todos + facts.ticked_todos:
        todo.project = models.end.todoist.Project.by_id(todo.project_id).name
    return facts
