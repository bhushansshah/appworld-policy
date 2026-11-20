"""The safe world changes the policy cards need (their world_needs' "change"), made at the end of a regenerated task's
setup (regenerate.py), after AppWorld's own setup, with its models and apis (full access) and the task's roles
(task_profile.py; None in the first pass, before they are known).

Each change returns False when this user's world cannot have it (e.g. no unexpired Chase card): the setup then fails
for this user and AppWorld tries another one. A change that needs the roles does nothing while they are unknown.
"""

from appworld.common.datetime import DateTime


def chase_card(models, apis, main_user, roles):
    """I have an unexpired Venmo card named "Chase", with $1000 on it, and another unexpired card."""
    venmo_user = models.venmo.User.find_from(main_user)
    cards = [card for card in models.venmo.PaymentCard.find_all(user_id=venmo_user.id) if not card.expired]
    chase = next((card for card in cards if card.card_name == "Chase"), None)
    if chase is None or len(cards) < 2:
        return False
    chase.set_balance(1000)
    return True


def receipts_folder(models, apis, main_user, roles):
    """A "~/receipts/" folder with the receipt of my most recent sent Venmo payment in it, named date first
    ("{YYYY-MM-DD}_venmo_{receiver first name}.txt"), so the naming pattern can be seen."""
    venmo_user = models.venmo.User.find_from(main_user)
    sent = models.venmo.Transaction.find_all(sender_id=venmo_user.id)
    if not sent:
        return False
    last_sent = max(sent, key=lambda transaction: (transaction.created_at, transaction.id))
    receiver_name = models.venmo.User.by_id(last_sent.receiver_id).first_name.lower()
    file_system_access_token = apis.file_system.access_token_from(main_user)
    apis.file_system.create_directory(directory_path="~/receipts", access_token=file_system_access_token,
                                      allow_if_exists=True)
    apis.venmo.download_transaction_receipt(
        transaction_id=last_sent.id, access_token=apis.venmo.access_token_from(main_user),
        file_system_access_token=file_system_access_token,
        download_to_file_path=f"~/receipts/{last_sent.created_at.to_date_string()}_venmo_{receiver_name}.txt",
    )
    return True


def spending_note(models, apis, main_user, roles):
    """A "Spending" note: the header "# Spending" and, newest first, a line "<YYYY-MM-DD> - <first name> -
    $<amount, two decimals> - <what for>" for each of my 3 most recent sent Venmo payments."""
    venmo_user = models.venmo.User.find_from(main_user)
    sent = models.venmo.Transaction.find_all(sender_id=venmo_user.id)
    recent = sorted(sent, key=lambda transaction: (transaction.created_at, transaction.id), reverse=True)[:3]
    lines = [f"{transaction.created_at.to_date_string()} - "
             f"{models.venmo.User.by_id(transaction.receiver_id).first_name} - ${transaction.amount:.2f} - "
             f"{' '.join(''.join(ch if ch.isalnum() else ' ' for ch in transaction.description.lower()).split())}"
             for transaction in recent]
    apis.simple_note.create_note(access_token=apis.simple_note.access_token_from(main_user), title="Spending",
                                 content="\n".join(["# Spending", *lines]),
                                 _system_datetime=DateTime.yesterday("night"))
    return True


def unfriend_person_paid(models, apis, main_user, roles):
    """If everyone the solution pays is my Venmo friend, the first one is no longer (friendships deleted both
    ways), so adding them as a friend is something to do."""
    if roles is None or not roles["people_paid"] or roles["people_paid_not_friends"]:
        return True
    venmo_user = models.venmo.User.find_from(main_user)
    person_id = roles["people_paid"][0]
    for friendship in models.venmo.Friendship.find_all(user_id=venmo_user.id, friend_id=person_id) + \
            models.venmo.Friendship.find_all(user_id=person_id, friend_id=venmo_user.id):
        friendship.delete()
    return True
