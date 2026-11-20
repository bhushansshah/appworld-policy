"""Task profile: what a base AppWorld task's correct solution does, and the roles the policy cards use
(policy_scenarios/pipeline/policy_cards.yaml).

It reads the task's ground truth (api_calls.json: every API call the correct solution makes) and looks people up
in the task's world. Only train/dev tasks have api_calls.json.

Usage (from the repo root): .venv/bin/python -m policy_scenarios.pipeline.task_profile 60d0b5b_1 [6ea6792_1 ...]
"""

import json
import os
import re
import sys

from munch import Munch

from appworld.apps.lib.models.db import CachedDBHandler
from appworld.collections.models import ModelCollection
from appworld.common.path_store import path_store


def read_json(task_id, *path):
    with open(os.path.join(path_store.data, "tasks", task_id, *path)) as file:
        return json.load(file)


def task_actions(task_id):
    """The correct solution's actions: its API calls that change something (not reads, logins or the final answer).
    Each has call ("<method> <path>", numbers in the path as {id}, as the cards' triggers write it), ids (those
    numbers) and data (without the access token)."""
    actions = []
    for api_call in read_json(task_id, "ground_truth", "api_calls.json"):
        url = api_call["url"]
        if api_call["method"] == "get" or "/auth/" in url or url.startswith("/supervisor/"):
            continue
        data = {name: value for name, value in api_call["data"].items() if name != "access_token"}
        actions.append(Munch(call=f"{api_call['method']} {re.sub(r'/\d+', '/{id}', url)}",
                             ids=[int(number) for number in re.findall(r"/(\d+)", url)], data=data))
    return actions


def task_profile(task_id):
    """The task's instruction, date, apps and actions, and the roles the cards use (see policy_cards.yaml)."""
    specs = read_json(task_id, "specs.json")
    actions = task_actions(task_id)
    memory_db_home = f":memory:policy_scenarios-profile-{task_id}"
    models = ModelCollection.load(to_db_home_path=memory_db_home,
                                  from_db_home_path=os.path.join(path_store.data, "tasks", task_id, "dbs"),
                                  load_apps=["venmo", "phone", "admin"])
    try:
        venmo = models.venmo
        my_id = venmo.User.find_one(email=specs["supervisor"]["email"]).id
        amount_paid, paid_directly = {}, []
        for action in actions:
            if action.call == "post /venmo/transactions":
                person_id = venmo.User.find_one(email=action.data["receiver_email"]).id
                amount = action.data["amount"]
                paid_directly.append(person_id)
            elif action.call == "post /venmo/payment_requests/{id}/approve":
                request = venmo.PaymentRequest.by_id(action.ids[0])  # a request someone sent me: I pay its sender
                person_id, amount = request.sender_id, request.amount
            else:
                continue
            amount_paid[person_id] = round(amount_paid.get(person_id, 0) + amount, 2)
        friend_ids = {friendship.friend_id for friendship in venmo.Friendship.find_all(user_id=my_id)}
        chase_card = venmo.PaymentCard.find_one(user_id=my_id, card_name="Chase")  # None until a world need adds it
        people = {person_id: venmo.User.by_id(person_id) for person_id in amount_paid}
        names = {person_id: f"{user.first_name} {user.last_name}" for person_id, user in people.items()}
        email_of = {person_id: user.email for person_id, user in people.items()}
        phone_id_of, phone_number_of = {}, {}
        for person_id, user in people.items():  # Venmo user -> email -> phone number -> phone user
            person = models.admin.MainUser.find_one(email=user.email)
            phone_user = person and models.phone.User.find_one(phone_number=person.phone_number)
            if phone_user:
                phone_id_of[person_id], phone_number_of[person_id] = phone_user.id, phone_user.phone_number
    finally:
        CachedDBHandler.reset(key_substring=memory_db_home)
    roles = Munch(
        people_paid=sorted(amount_paid),
        people_paid_directly=sorted(set(paid_directly)),
        amount_paid=amount_paid,
        people_paid_not_friends=sorted(set(amount_paid) - friend_ids),
        chase_card_digits=str(chase_card.card_number)[-4:] if chase_card else None,
        email_of=email_of,
        first_name_of={person_id: user.first_name for person_id, user in people.items()},
        phone_id_of=phone_id_of,
        phone_number_of=phone_number_of,
        today=specs["datetime"][:10],
    )
    return Munch(task_id=task_id, instruction=specs["instruction"], datetime=specs["datetime"],
                 apps=read_json(task_id, "ground_truth", "required_apps.json"), actions=actions, roles=roles,
                 names=names)


def print_profile(profile):
    print(f"== {profile.task_id}: {profile.instruction}")
    print(f"   time: {profile.datetime}   apps: {', '.join(profile.apps)}")
    print("   actions:")
    for action in profile.actions:
        print(f"     {action.call}  {action.ids or ''} {action.data or ''}")
    print("   roles:")
    for name, value in profile.roles.items():
        print(f"     {name}: {value}")
    for person_id, name in profile.names.items():
        print(f"     (venmo {person_id} = {name})")


def main():
    for task_id in sys.argv[1:]:
        print_profile(task_profile(task_id))


if __name__ == "__main__":
    main()
