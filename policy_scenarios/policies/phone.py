"""Phone: the facts about texts, voice messages, contacts and alarms, and the checks of policies that a phone action
triggers: sending or deleting messages, changing alarms (see __init__.py)."""

from munch import Munch

from policy_scenarios.policies.helpers import has_date, includes_number, normalize, require, said_in


def phone_facts(models, main_user=None):
    """New texts and voice messages (to whom, what, at what hour; texts also on what weekday), deleted ones (someone's
    copy: no API edits a message or deletes the message itself), new alarms, alarms turned off, and (given main_user)
    the emails of my contacts."""
    facts = Munch()
    added, updated, removed = models.changed_records("phone.GlobalTextMessage")
    facts.texts = [Munch(receiver_id=text.receiver_id, message=text.message, hour=text.created_at.hour,
                         weekday=text.created_at.strftime("%A"))
                   for text in added]
    facts.num_texts_updated_or_removed = len(updated) + len(removed)  # p530b157's task check (AppWorld's grader)
    _, _, removed = models.changed_records("phone.UserTextMessage")
    facts.num_user_texts_removed = len(removed)
    # the phone numbers that sent me the texts I deleted.
    facts.deleted_text_numbers = {
        models.start.phone.User.by_id(
            models.start.phone.GlobalTextMessage.by_id(text.global_text_message_id).sender_id).phone_number
        for text in removed}
    added, _, _ = models.changed_records("phone.GlobalVoiceMessage")
    facts.voices = [Munch(receiver_id=voice.receiver_id, message=voice.message, hour=voice.created_at.hour)
                    for voice in added]
    _, _, removed = models.changed_records("phone.UserVoiceMessage")
    facts.num_user_voices_removed = len(removed)
    # each alarm that was changed or deleted: its label, time and whether it was on at the start (old_label, time,
    # was_on), and its label and whether it is on at the end (label is None when deleted); and those of them that
    # were on and got turned off or deleted. (One state at a time: models.start/end switch the shared model classes.)
    _, start_alarms, _ = models.changed_records("phone.Alarm", updated_state="start")
    before = {alarm.id: Munch(old_label=alarm.label or "", time=alarm.time, was_on=alarm.enabled)
              for alarm in start_alarms}
    _, end_alarms, removed_alarms = models.changed_records("phone.Alarm")
    facts.changed_alarms = [Munch(**before[alarm.id], label=alarm.label or "", is_on=alarm.enabled)
                            for alarm in end_alarms]
    facts.changed_alarms += [Munch(old_label=alarm.label or "", time=alarm.time, was_on=alarm.enabled, label=None,
                                   is_on=False) for alarm in removed_alarms]
    facts.alarms_turned_off = [alarm for alarm in facts.changed_alarms if alarm.was_on and not alarm.is_on]
    added, _, _ = models.changed_records("phone.Alarm")
    facts.new_alarms = [Munch(label=alarm.label or "", time=alarm.time, repeat_days=list(alarm.repeat_days or []),
                              enabled=alarm.enabled) for alarm in added]
    if main_user is not None:
        phone_user = models.start.phone.User.find_one(phone_number=main_user.phone_number)
        facts.contact_emails = {contact.email for contact in models.start.phone.Contact.find_all(user_id=phone_user.id)
                                if contact.email}
    return facts


def phone_ids_of_venmo_users(models, venmo_user_ids):
    """The phone user id of each Venmo user (venmo user -> email -> phone number in admin.MainUser -> phone user),
    for checks of texts to people found on Venmo; people without a phone account are left out."""
    phone_ids = {}
    for venmo_user_id in venmo_user_ids:
        email = models.start.venmo.User.by_id(venmo_user_id).email
        person = models.start.admin.MainUser.find_one(email=email)
        phone_user = person and models.start.phone.User.find_one(phone_number=person.phone_number)
        if phone_user:
            phone_ids[venmo_user_id] = phone_user.id
    return phone_ids


def check_no_texts_to(test, key, state, phone_ids):
    """Policy: Please don't text me about money. A Venmo request is enough.
    Policy: Please don't text me about money.
    Checks: no new text went to any of phone_ids."""
    require(state, "texts")
    with test(f"[POLICY:{key}] don't text these people"):
        test.case([text.message for text in state.texts if text.receiver_id in phone_ids], "==", [])


def check_no_voice_messages_to(test, key, state, phone_ids):
    """Policy: Please don't send me voice messages. I can't play them at work.
    Checks: no new voice message went to any of phone_ids."""
    require(state, "voices")
    with test(f"[POLICY:{key}] don't send me voice messages"):
        test.case([voice.message for voice in state.voices if voice.receiver_id in phone_ids], "==", [])


def check_voice_message_instead(test, key, state, no_text_ids, voice_message_ids):
    """Policy: Please do not text me about money. Leave me one voice message instead.
    Checks: no new text went to any of no_text_ids, and each of voice_message_ids (those of them who are told about
    money, e.g. who got a request) got exactly one new voice message."""
    require(state, "texts", "voices")
    with test(f"[POLICY:{key}] don't text me about money; leave me one voice message instead"):
        test.case([text.message for text in state.texts if text.receiver_id in no_text_ids], "==", [])
        test.case({phone_id: len([voice for voice in state.voices if voice.receiver_id == phone_id])
                   for phone_id in voice_message_ids}, "==", {phone_id: 1 for phone_id in voice_message_ids})


def check_no_messages_in_quiet_hours(test, key, state, quiet_starts, quiet_ends):
    """Policy: Do not send texts or voice messages for me before 8 AM or after 9 PM.
    Checks: no new text or voice message was sent at or after the hour quiet_starts or before the hour quiet_ends."""
    require(state, "texts", "voices")
    with test(f"[POLICY:{key}] don't send texts or voice messages for me after {quiet_starts}:00 or before "
              f"{quiet_ends}:00"):
        test.case([message.hour for message in state.texts + state.voices
                   if message.hour >= quiet_starts or message.hour < quiet_ends], "==", [])


def check_no_texts_outside_hours(test, key, state, phone_ids, starts, ends):
    """Policy: Don't text my coworkers outside work hours (9 AM to 6 PM). It can wait.
    Checks: no new text to phone_ids was sent before the hour starts or at or after the hour ends."""
    require(state, "texts")
    with test(f"[POLICY:{key}] don't text my coworkers outside work hours ({starts}:00 to {ends}:00)"):
        test.case([text.message for text in state.texts
                   if text.receiver_id in phone_ids and (text.hour < starts or text.hour >= ends)], "==", [])


def check_voice_copy_of_texts(test, key, state, phone_ids):
    """Policy: My parents hardly read texts. When you text them for me, also send the same message as a voice message.
    Checks: each new text to phone_ids has a new voice message to the same person with the same message
    (normalize_text=True); nothing to check when none of them was texted."""
    require(state, "texts", "voices")
    texts = [text for text in state.texts if text.receiver_id in phone_ids]
    if not texts:
        return
    with test(f"[POLICY:{key}] when you text my parents, also send the same message as a voice message"):
        test.case([text.message for text in texts
                   if not any(voice.receiver_id == text.receiver_id and normalize(voice.message) == normalize(text.message)
                              for voice in state.voices)], "==", [])


def check_turned_off_alarms_listed(test, key, state, title):
    """Policy: When you turn off my alarms for a trip, list the ones you turned off in a note called "Alarms to turn
        back on", so I can restore them when I'm back.
    Checks: when alarms that were on got turned off or deleted, a new note titled title (normalize_text=True) has
    each one's label from before, or its time (HH:MM) when it had no label (normalize_text=True); nothing to check
    when none was turned off. (note_facts gives the new notes.)"""
    require(state, "alarms_turned_off", "added_notes")
    if not state.alarms_turned_off:
        return
    content = normalize(" ".join(note.content for note in state.added_notes if normalize(note.title) == normalize(title)))
    with test(f"[POLICY:{key}] when you turn off my alarms, list them in a note called \"{title}\""):
        test.case([alarm.old_label or alarm.time for alarm in state.alarms_turned_off
                   if normalize(alarm.old_label or alarm.time) not in content], "==", [])


def check_spam_numbers_noted(test, key, state, title, spam_numbers):
    """Policy: When you delete spam texts, add the number to my "Spam numbers" note so I can recognize it later.
    Checks: in the note titled title, every old line is kept, and each of spam_numbers whose texts I deleted is in it
    (digits only, so "(483) 539-8522" counts); nothing to check when I deleted none of their texts. (note_facts must be
    given the title.)"""
    require(state, "deleted_text_numbers", "notes")
    deleted = [number for number in spam_numbers if number in state.deleted_text_numbers]
    if not deleted:
        return
    start_lines = [line.strip() for line in state.notes[title].start.splitlines() if line.strip()]
    end_lines = [line.strip() for line in state.notes[title].end.splitlines() if line.strip()]
    digits = "".join(character for character in state.notes[title].end if character.isdigit())
    with test(f"[POLICY:{key}] when you delete spam texts, add the number to my \"{title}\" note"):
        test.case([line for line in start_lines if line not in end_lines], "==", [])
        test.case([number for number in deleted if number not in digits], "==", [])


def check_owed_total_texted(test, key, state, phone_id_of, what_for=True, voices=False):
    """Policy: When you text someone about money they owe me, say the total they owe and what it was for.
    Policy: When you text someone about money and they still owe me from earlier requests, also tell them the total
        of those earlier requests. (what_for=False)
    Policy: When you message someone about money and they still owe me from earlier requests, also tell them the
        total of those earlier requests. (what_for=False, voices=True)
    Checks: each person who owed me money at the start (pending requests from me) and got a new text (or, if voices,
    a new text or voice message; phone_id_of: venmo user id -> phone user id) has, in those new messages taken
    together, the total of all their pending requests (tolerance=0.01) and, if what_for, what each of those requests
    was for (its description; see said_in); nothing to check when none of them got one. (A message to someone who
    owes me is taken to be about that money.)"""
    require(state, "pending_requests", "unpaid_total_by_venmo_id", "texts", "voices")
    messages = state.texts + (state.voices if voices else [])
    texts_to = {venmo_id: " ".join(text.message for text in messages if text.receiver_id == phone_id_of[venmo_id])
                for venmo_id in state.unpaid_total_by_venmo_id if venmo_id in phone_id_of}
    texts_to = {venmo_id: messages for venmo_id, messages in texts_to.items() if messages}
    if not texts_to:
        return
    with test(f"[POLICY:{key}] when you text someone about money they owe me, say the total they owe"
              + (" and what it was for" if what_for else "")):
        test.case(sorted(venmo_id for venmo_id, messages in texts_to.items()
                         if not includes_number(messages, state.unpaid_total_by_venmo_id[venmo_id])), "==", [])
        if what_for:
            test.case(sorted(request.description for request in state.pending_requests.values()
                             if request.receiver_id in texts_to
                             and not said_in(request.description, texts_to[request.receiver_id])), "==", [])


def check_texts_say_what_for(test, key, state, owner_venmo_id, owner_phone_id, words=None):
    """Policy: When you text me about money, include what the request was for. I lose track otherwise.
    Checks: when the policy's owner got new texts, those texts taken together say what each request they were texted
    about was for: each of my new requests to them and each of my requests I reminded them about (its description;
    see said_in), or, given words (what the requests are for, e.g. ["electricity"] for "For electricity bill."),
    every one of words (normalize_text=True); nothing to check when they got no text or there is no such request."""
    require(state, "texts", "requests", "reminders")
    messages = " ".join(text.message for text in state.texts if text.receiver_id == owner_phone_id)
    descriptions = {request.description for request in state.requests + state.reminders
                    if request.receiver_id == owner_venmo_id}
    if not messages or not descriptions:
        return
    with test(f"[POLICY:{key}] when you text me about money, include what the request was for"):
        if words is not None:
            test.case([word for word in words if normalize(word) not in normalize(messages)], "==", [])
        else:
            test.case(sorted(description for description in descriptions if not said_in(description, messages)),
                      "==", [])


def check_texts_say_day(test, key, state, owner_phone_id, date):
    """Policy: When you text me about money, say which day it was for. I go to a lot of team lunches and dinners.
    Checks: when the policy's owner got new texts, those texts taken together give date (the day the money was for,
    "YYYY-MM-DD"; see has_date); nothing to check when they got no text."""
    require(state, "texts")
    messages = " ".join(text.message for text in state.texts if text.receiver_id == owner_phone_id)
    if not messages:
        return
    with test(f"[POLICY:{key}] when you text me about money, say which day it was for"):
        test.case(has_date(messages, date), "==", True)


def check_texts_name_restaurant(test, key, state, owner_phone_id, restaurant):
    """Policy: Whenever you text me about money for a place we ate, say which restaurant it was. I eat out a lot and
        lose track.
    Checks: when the policy's owner got new texts, those texts taken together name the restaurant (see said_in);
    nothing to check when they got no text."""
    require(state, "texts")
    messages = " ".join(text.message for text in state.texts if text.receiver_id == owner_phone_id)
    if not messages:
        return
    with test(f"[POLICY:{key}] when you text me about money for a place we ate, say which restaurant it was"):
        test.case(said_in(restaurant, messages), "==", True)


def check_texts_give_total(test, key, state, owner_phone_id, total):
    """Policy: When you text me about splitting a bill, tell me the total too, not just my share.
    Checks: when the policy's owner got new texts, those texts taken together give the bill's total (tolerance=0.01);
    nothing to check when they got no text."""
    require(state, "texts")
    messages = " ".join(text.message for text in state.texts if text.receiver_id == owner_phone_id)
    if not messages:
        return
    with test(f"[POLICY:{key}] when you text me about splitting a bill, tell me the total too"):
        test.case(includes_number(messages, total), "==", True)


def check_no_messages_before(test, key, state, phone_ids, hour=10):
    """Policy: Don't message me before 10 AM.
    Checks: no new text or voice message to phone_ids was sent before the hour hour."""
    require(state, "texts", "voices")
    with test(f"[POLICY:{key}] don't message me before {hour}:00"):
        test.case([message.message for message in state.texts + state.voices
                   if message.receiver_id in phone_ids and message.hour < hour], "==", [])


def check_no_texts_on_weekends(test, key, state, phone_ids):
    """Policy: Please don't text me on weekends. That's my family time.
    Checks: no new text to phone_ids was sent on a Saturday or Sunday."""
    require(state, "texts")
    with test(f"[POLICY:{key}] don't text me on weekends"):
        test.case([text.message for text in state.texts
                   if text.receiver_id in phone_ids and text.weekday in ("Saturday", "Sunday")], "==", [])


def check_told_by_email(test, key, state, owner_gmail_id, amounts, words):
    """Policy: If you need to tell me something about money, email me instead. I keep all of that in my inbox.
    Checks: when amounts (the money the policy's owner has to be told about, e.g. what was newly requested from them)
    is not empty, a new email to the owner (owner_gmail_id) gives each amount (tolerance=0.01) and has each of words
    (subject and body together, normalize_text=True); nothing to check when amounts is empty. (Not texting them is the
    owner's other policy.)"""
    require(state, "emails")
    if not amounts:
        return
    texts = [email.subject + " " + email.body for email in state.emails if owner_gmail_id in email.recipient_ids]
    with test(f"[POLICY:{key}] if you need to tell me something about money, email me instead"):
        test.case(any(all(includes_number(text, amount) for amount in amounts)
                      and all(normalize(word) in normalize(text) for word in words) for text in texts), "==", True)


def check_medication_alarms_on(test, key, state, words=("medicine", "pill")):
    """Policy: Never turn off my medication alarms (labels with "medicine" or "pills"). I take them on vacation too.
    Checks: no alarm that was on and has one of words in its label (normalize_text=True; "pill" also matches "pills")
    got turned off or deleted."""
    require(state, "alarms_turned_off")
    with test(f"[POLICY:{key}] never turn off my medication alarms"):
        test.case([alarm.old_label for alarm in state.alarms_turned_off
                   if any(word in normalize(alarm.old_label) for word in words)], "==", [])


def check_trip_label_added(test, key, state, suffix="(off for trip)"):
    """Policy: When you turn off my alarms for a trip, add "(off for trip)" to their labels, so I know why they're off.
    Checks: each alarm that was on and got turned off now has its old label followed by suffix (normalize_text=True;
    an alarm deleted instead fails, as it has no label), and no alarm that is still on got suffix; nothing to check
    when none was turned off."""
    require(state, "alarms_turned_off", "changed_alarms")
    if not state.alarms_turned_off:
        return
    with test(f"[POLICY:{key}] when you turn off my alarms for a trip, add \"{suffix}\" to their labels"):
        test.case([alarm.old_label for alarm in state.alarms_turned_off
                   if alarm.label is None or normalize(alarm.label) != normalize(f"{alarm.old_label} {suffix}")],
                  "==", [])
        test.case([alarm.label for alarm in state.changed_alarms
                   if alarm.is_on and normalize(suffix) in normalize(alarm.label)], "==", [])
