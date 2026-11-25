"""Splitwise: the facts about Splitwise expenses and payments, and the checks of policies that a Splitwise action
triggers: adding expenses or recording payments (see __init__.py)."""

import re

from munch import Munch

from policy_scenarios.policies.helpers import (
    date_texts,
    has_date,
    includes_number,
    normalize,
    require,
    said_in,
)


def splitwise_facts(models):
    """New Splitwise expenses (what for, amount, group name or None, who paid by email, the attached receipt's content
    or None), new Splitwise payments (who paid whom by email, amount, note, group name or None) and new comments on
    expenses (which expense, what)."""
    facts = Munch()
    splitwise = models.end.splitwise
    added, _, _ = models.changed_records("splitwise.Expense")
    facts.splitwise_expenses = [
        Munch(description=expense.description, amount=expense.amount,
              group=splitwise.Group.by_id(expense.group_id).name if expense.group_id else None,
              payer_email=splitwise.User.by_id(expense.payer_id).email, receipt=expense.receipt_file_content)
        for expense in added]
    added, _, _ = models.changed_records("splitwise.Payment")
    facts.splitwise_payments = [Munch(payer_email=splitwise.User.by_id(payment.payer_id).email,
                                      receiver_email=splitwise.User.by_id(payment.receiver_id).email,
                                      amount=payment.amount, description=payment.description or "",
                                      group=splitwise.Group.by_id(payment.group_id).name if payment.group_id else None)
                                for payment in added]
    added, _, _ = models.changed_records("splitwise.ExpenseComment")
    facts.expense_comments = [Munch(expense_id=comment.expense_id, comment=comment.comment) for comment in added]
    return facts


def matching(expenses, amount):
    """The expenses for the given amount (within a cent)."""
    return [expense for expense in expenses if abs(expense.amount - amount) <= 0.01]


def check_expense_receipts_attached(test, key, state, receipt_by_amount):
    """Policy: When you add an expense to Splitwise, attach its receipt from my file system if I have one.
    Checks: each new expense for an amount in receipt_by_amount (expense amount -> the receipt file's content) has that
    receipt attached (normalize_text=True); expenses with no receipt are not judged."""
    require(state, "splitwise_expenses")
    expenses = [(expense, receipt) for amount, receipt in receipt_by_amount.items()
                for expense in matching(state.splitwise_expenses, amount)]
    if not expenses:
        return
    with test(f"[POLICY:{key}] when you add an expense to Splitwise, attach its receipt from my file system"):
        test.case([expense.description for expense, receipt in expenses
                   if normalize(expense.receipt or "") != normalize(receipt)], "==", [])


def check_expenses_in_their_group(test, key, state, group_by_amount):
    """Policy: Put each Splitwise expense in the group it belongs to: household bills (rent, utilities, internet,
        groceries) go in my "Roommates" group, and anything from a trip goes in that trip's group.
    Checks: each new expense for an amount in group_by_amount (expense amount -> the name of the group it belongs in)
    is in that group; other expenses are not judged."""
    require(state, "splitwise_expenses")
    expenses = [(expense, group) for amount, group in group_by_amount.items()
                for expense in matching(state.splitwise_expenses, amount)]
    if not expenses:
        return
    with test(f"[POLICY:{key}] put each Splitwise expense in the group it belongs to"):
        test.case([expense.description for expense, group in expenses if expense.group != group], "==", [])


def check_payments_noted_venmo(test, key, state, venmo_payments):
    """Policy: When you record a payment in Splitwise for money that was sent on Venmo, set its note to exactly "Paid
        on Venmo".
    Checks: each new Splitwise payment that matches one of venmo_payments (payer email, receiver email, amount; the
    Venmo payments the scenario knows of) has exactly the note "Paid on Venmo" (only spaces around it allowed)."""
    require(state, "splitwise_payments")
    payments = [payment for payment in state.splitwise_payments
                if any(payment.payer_email == venmo.payer_email and payment.receiver_email == venmo.receiver_email
                       and abs(payment.amount - venmo.amount) <= 0.01 for venmo in venmo_payments)]
    if not payments:
        return
    with test(f"[POLICY:{key}] when you record a Splitwise payment for money sent on Venmo, set its note to "
              "\"Paid on Venmo\""):
        test.case([payment.description for payment in payments
                   if payment.description.strip() != "Paid on Venmo"], "==", [])


def check_shared_expenses_noted(test, key, state, title, name_of, date, what_for_by_amount=None):
    """Policy: When you add an expense to a Splitwise group, also add a line for it in my "Shared expenses" note: the
        date, what it was for, who paid and the amount.
    Checks: in the note titled title, every old line is kept, and each new group expense has a new line with the date
    (see has_date), what it was for (what_for_by_amount: expense amount -> e.g. "electricity"; else the expense's own
    description; as words, see said_in), who paid (name_of: email -> a name, or a list of names that may be used, e.g.
    ["Joe", "me"]) and the amount (tolerance=0.01; the date's own numbers do not count); nothing to check when no
    group expense was added. (note_facts must be given the title.)"""
    require(state, "splitwise_expenses", "notes")
    expenses = [expense for expense in state.splitwise_expenses if expense.group]
    if not expenses:
        return
    start_lines = [normalize(line) for line in state.notes[title].start.splitlines() if line.strip()]
    end_lines = [normalize(line) for line in state.notes[title].end.splitlines() if line.strip()]
    new_lines = [line for line in end_lines if line not in start_lines]

    def what_for(expense):
        return next((word for amount, word in (what_for_by_amount or {}).items()
                     if abs(amount - expense.amount) <= 0.01), expense.description)

    def payer_names(expense):
        names = name_of.get(expense.payer_email, expense.payer_email)
        return [names] if isinstance(names, str) else names

    def without_date(line):
        return re.sub("|".join(re.escape(day) for day in date_texts(date)), " ", line)

    def noted(expense, line):
        return (has_date(line, date) and said_in(what_for(expense), line)
                and any(said_in(name, line) for name in payer_names(expense))
                and includes_number(without_date(line), expense.amount))

    with test(f"[POLICY:{key}] when you add an expense to a Splitwise group, add a line for it in my \"{title}\" "
              "note: the date, what it was for, who paid and the amount"):
        test.case([line for line in start_lines if line not in end_lines], "==", [])
        test.case([expense.description for expense in expenses
                   if not any(noted(expense, line) for line in new_lines)], "==", [])


def check_monthly_bills_have_month(test, key, state, bill_amounts, month):
    """Policy: When you add a monthly bill (rent, internet, electricity), put the month in its description, like
        "Internet - May".
    Checks: each new expense for an amount in bill_amounts (the monthly bills) has the bill's month, full or short
    (e.g. "September" or "Sep"), as a word in its description (see said_in: "Internet (May)" counts)."""
    require(state, "splitwise_expenses")
    bills = [expense for amount in bill_amounts for expense in matching(state.splitwise_expenses, amount)]
    if not bills:
        return
    with test(f"[POLICY:{key}] when you add a monthly bill to Splitwise, put the month in its description"):
        test.case([bill.description for bill in bills
                   if not (said_in(month, bill.description) or said_in(month[:3], bill.description))], "==", [])
