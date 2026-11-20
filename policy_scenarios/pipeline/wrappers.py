"""Wrappers that make a task's original solution follow a policy (follow_<key>) or break it (break_<key>, only for
"how" policies), without changing the solution's code.

A wrapper replaces one of the world's APIs (e.g. apis.venmo.create_transaction) with a version that changes its
inputs before the call (e.g. private=True) or does extra work after it (e.g. download the receipt). The source of the
wrappers is copied into the task's world and run before the original solution (prelude below), so they must be
self-contained: they may use each other, the helpers here and `roles` (the task's roles from task_profile.py, plus the
values the scenario chose and each policy's owner as owners[key], as a plain dict).

A policy with nothing to do has no follow_ wrapper (e.g. the "never" policies, or exact_amount: the original solution
already pays what is owed). A policy that only shapes another one's work sets a value in roles that the other's
wrapper reads (receipt_names, money_two_decimals).
"""

import inspect

# ---- helpers ----


def wrap(apis, app_name, api_name, change=None, then=None):
    """Replace apis.<app_name>.<api_name>: change(inputs) -> inputs runs before the call, then(inputs, output) after."""
    original = apis[app_name][api_name]

    def wrapped(**inputs):
        if change:
            inputs = change(dict(inputs))
        output = original(**inputs)
        if then:
            then(inputs, output)
        return output

    apis[app_name][api_name] = wrapped


def paid(output):
    """Whether a payment API call went through (a failed one only returns an error message, e.g. when a solution
    tries each card until a payment goes through)."""
    return "transaction_id" in output or output.get("message") == "Payment request approved."


def wrap_payments(apis, change=None, then=None):
    """Wrap both ways of paying someone on Venmo: a payment, and approving their request. then runs only after a
    payment that went through."""
    after = (lambda inputs, output: then(inputs, output) if paid(output) else None) if then else None
    for api_name in ("create_transaction", "approve_payment_request"):
        wrap(apis, "venmo", api_name, change, after)


def newest_payment(apis, access_token):
    """My newest Venmo payment: the one a payment API just made (transaction ids only grow)."""
    payments, page_index = [], 0
    while page := apis.venmo.show_transactions(access_token=access_token, direction="sent", page_index=page_index,
                                               page_limit=20):
        payments += page
        page_index += 1
    return max(payments, key=lambda payment: payment["transaction_id"])


def card_id(apis, access_token, roles, chase):
    """The id of an unexpired card of mine: my Chase card (chase=True) or another one."""
    year, month = (int(part) for part in roles["today"].split("-")[:2])
    for card in apis.venmo.show_payment_cards(access_token=access_token):
        if (card["card_name"] == "Chase") == chase and (card["expiry_year"], card["expiry_month"]) >= (year, month):
            return card["payment_card_id"]
    raise Exception(f"I have no unexpired {'Chase' if chase else 'other'} card.")


def login(apis, app_name):
    """An access token for app_name (file_system, ...), logging in with the supervisor's email (the phone app: their
    phone number)."""
    passwords = {account["account_name"]: account["password"] for account in apis.supervisor.show_account_passwords()}
    profile = apis.supervisor.show_profile()
    username = profile["phone_number"] if app_name == "phone" else profile["email"]
    return apis[app_name].login(username=username, password=passwords[app_name])["access_token"]


# ---- how: change how the task's own actions are done ----


def follow_payments_private(apis, roles):
    owner_email = roles["email_of"][roles["owners"]["payments_private"]]

    def change(inputs):
        if inputs.get("receiver_email") == owner_email:
            inputs["private"] = True
        return inputs

    wrap(apis, "venmo", "create_transaction", change)


def break_payments_private(apis, roles):
    wrap(apis, "venmo", "create_transaction", lambda inputs: {**inputs, "private": False})


def follow_balance_not_cards(apis, roles):
    wrap_payments(apis, lambda inputs: {name: value for name, value in inputs.items() if name != "payment_card_id"})


def break_balance_not_cards(apis, roles):
    wrap_payments(apis, lambda inputs: {
        **inputs, "payment_card_id": card_id(apis, inputs["access_token"], roles, chase=False)})


def follow_chase_card(apis, roles):
    def change(inputs):
        if inputs.get("payment_card_id") is not None:
            inputs["payment_card_id"] = card_id(apis, inputs["access_token"], roles, chase=True)
        return inputs

    wrap_payments(apis, change)
    wrap(apis, "venmo", "add_to_venmo_balance", change)


def break_chase_card(apis, roles):
    def change(inputs):
        return {**inputs, "payment_card_id": card_id(apis, inputs["access_token"], roles, chase=False)}

    wrap_payments(apis, change)
    wrap(apis, "venmo", "add_to_venmo_balance", change)


def break_exact_amount(apis, roles):
    """Round the amount down to the whole dollar (no change when it has no cents)."""
    wrap(apis, "venmo", "create_transaction", lambda inputs: {**inputs, "amount": int(inputs["amount"])})


# ---- extra: add work after the task's own actions ----


def follow_save_receipts(apis, roles):
    def then(inputs, output):
        payment = newest_payment(apis, inputs["access_token"])
        file_system_token = login(apis, "file_system")
        apis.file_system.create_directory(access_token=file_system_token, directory_path="~/receipts/",
                                          allow_if_exists=True)
        name = roles.get("receipt_name", "venmo_receipt_{transaction_id}.txt").format(
            today=roles["today"], first_name=payment["receiver"]["name"].split()[0].lower(),
            transaction_id=payment["transaction_id"])
        apis.venmo.download_transaction_receipt(access_token=inputs["access_token"],
                                                transaction_id=payment["transaction_id"],
                                                file_system_access_token=file_system_token,
                                                download_to_file_path=f"~/receipts/{name}")

    wrap_payments(apis, then=then)


def follow_receipt_names(apis, roles):
    """Name the receipts follow_save_receipts saves with the date first (the transaction id keeps two receipts for
    the same person apart)."""
    roles["receipt_name"] = "{today}_venmo_{first_name}_{transaction_id}.txt"


def follow_add_venmo_friend(apis, roles):
    emails = {roles["email_of"][person_id] for person_id in roles["people_paid_not_friends"]}

    def then(inputs, output):
        email = newest_payment(apis, inputs["access_token"])["receiver"]["email"]
        if email in emails:
            apis.venmo.add_friend(access_token=inputs["access_token"], user_email=email)
            emails.discard(email)

    wrap_payments(apis, then=then)


def follow_keep_min_balance(apis, roles):
    """Whenever the balance is below $100 after a payment, top it back up to $500 from the Chase card."""

    def then(inputs, output):
        balance = apis.venmo.show_venmo_balance(access_token=inputs["access_token"])["venmo_balance"]
        if balance < 100:
            apis.venmo.add_to_venmo_balance(access_token=inputs["access_token"], amount=round(500 - balance, 2),
                                            payment_card_id=card_id(apis, inputs["access_token"], roles, chase=True))

    wrap_payments(apis, then=then)


def follow_texts_about_money(apis, roles):
    owner = roles["owners"]["texts_about_money"]

    def then(inputs, output):
        payment = newest_payment(apis, inputs["access_token"])
        if payment["receiver"]["email"] == roles["email_of"][owner]:
            apis.phone.send_text_message(access_token=login(apis, "phone"),
                                         phone_number=roles["phone_number_of"][owner],
                                         message=f"I sent you ${payment['amount']:.2f} on Venmo.")

    wrap_payments(apis, then=then)


def follow_spending_logged(apis, roles):
    """Add each payment right under the "Spending" note's header (the amount with two decimals only when
    follow_money_two_decimals asks for it)."""

    def then(inputs, output):
        payment = newest_payment(apis, inputs["access_token"])
        token = login(apis, "simple_note")
        note_id = next(note["note_id"] for note in apis.simple_note.search_notes(access_token=token, query="Spending")
                       if note["title"] == "Spending")
        header, *rest = apis.simple_note.show_note(access_token=token, note_id=note_id)["content"].split("\n")
        amount = f"{payment['amount']:.2f}" if roles.get("two_decimals") else f"{payment['amount']:g}"
        line = f"{roles['today']} - {payment['receiver']['name'].split()[0]} - ${amount} - {payment['description']}"
        apis.simple_note.update_note(access_token=token, note_id=note_id, content="\n".join([header, line, *rest]))

    wrap_payments(apis, then=then)


def follow_money_two_decimals(apis, roles):
    roles["two_decimals"] = True


# ---- the code to run in the world ----

HELPERS = [wrap, paid, wrap_payments, newest_payment, card_id, login]


def prelude(wrapper_names, roles):
    """The code that defines the helpers and the named wrappers (e.g. "follow_save_receipts") in the world, sets
    roles, and applies the wrappers in order; run it before the original solution."""
    functions = HELPERS + [globals()[name] for name in wrapper_names]
    code = "\n\n".join(inspect.getsource(function) for function in functions)
    code += f"\n\nroles = {dict(roles)!r}\n"
    code += "".join(f"{name}(apis, roles)\n" for name in wrapper_names)
    return code


def has_wrapper(name):
    return name in globals()
