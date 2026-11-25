"""File system: the facts about files and folders, and the checks of policies that a file action triggers: making,
moving or naming files and folders (see __init__.py)."""

import re

from munch import Munch

from policy_scenarios.policies.helpers import has_date, normalize, require, said_in


def file_facts(models, main_user, paths=()):
    """New files and deleted files (where, what, when made), how many files were added, edited or deleted (and the
    paths of the edited ones), the new folders and how many folders were added or deleted, my files at the start (and
    their names), and the content of the given files before and after (file_contents[path].start / .end, None if the
    file is missing). A moved file is a new file plus a deleted one (move_file copies, then deletes)."""
    facts = Munch()
    added, updated, removed = models.changed_records("file_system.File")
    facts.files = [Munch(tilde_path=file.tilde_path, content=file.content, created_at=file.created_at)
                   for file in added]
    facts.removed_files = [Munch(tilde_path=file.tilde_path, content=file.content, created_at=file.created_at)
                           for file in removed]
    facts.num_files_added = len(added)
    facts.num_files_updated_or_removed = len(updated) + len(removed)
    facts.num_files_removed = len(removed)
    facts.updated_file_paths = [file.tilde_path for file in updated]
    added, _, removed = models.changed_records("file_system.Directory")
    facts.new_directories = [directory.tilde_path for directory in added]
    facts.num_directories_added, facts.num_directories_removed = len(added), len(removed)
    user_id = models.start.file_system.User.find_one(email=main_user.email).id
    facts.start_files = [Munch(tilde_path=file.tilde_path, content=file.content, created_at=file.created_at)
                         for file in models.start.file_system.File.find_all(user_id=user_id)]
    facts.start_file_names = {file.tilde_path.split("/")[-1] for file in facts.start_files}
    facts.file_contents = Munch()
    for path in paths:
        contents = []
        for which in ("start", "end"):  # one state at a time: models.start/end switch the shared model classes
            files = [file.content for file in getattr(models, which).file_system.File.find_all(user_id=user_id)
                     if file.tilde_path == path]
            contents.append(files[0] if files else None)
        facts.file_contents[path] = Munch(start=contents[0], end=contents[1])
    return facts


def check_new_folders_lowercase(test, key, state):
    """Policy: When you make folders for me, name them in lowercase with underscores, like "grand_canyon".
    Checks: every new folder's name has only lowercase letters, digits and underscores."""
    require(state, "new_directories")
    names = [path.rstrip("/").split("/")[-1] for path in state.new_directories]
    with test(f"[POLICY:{key}] when you make folders for me, name them in lowercase with underscores"):
        test.case([name for name in names if not re.fullmatch(r"[a-z0-9_]+", name)], "==", [])


def check_new_file_names_lowercase(test, key, state):
    """Policy: Keep my file names lowercase, like "grocery_list.md". Mixed case trips me up when I search for files.
    Checks: every new file with a new name (not the name of a file I already had, so a moved file keeping its name
    is fine) has no capital letters in its name."""
    require(state, "files", "start_file_names")
    names = [file.tilde_path.split("/")[-1] for file in state.files]
    with test(f"[POLICY:{key}] keep my file names lowercase"):
        test.case([name for name in names if name not in state.start_file_names and name != name.lower()], "==", [])


def check_same_name_not_replaced(test, key, state, clash_paths):
    """Policy: If a file with the same name is already where you're moving one, don't replace it. Add "-1" to the new
        file's name.
    Checks: each file at clash_paths (one that was already where the task moves a file with the same name) still has
    its old content, and a new file sits next to it with "-1" added before the extension (e.g. "~/trash/notes.txt" ->
    "~/trash/notes-1.txt"). (file_facts must be given the clash paths.)"""
    require(state, "files", "file_contents")
    new_paths = [file.tilde_path for file in state.files]
    with test(f"[POLICY:{key}] if a file with the same name is already there, don't replace it; add \"-1\" to the new "
              "file's name"):
        test.case([path for path in clash_paths
                   if state.file_contents[path].end != state.file_contents[path].start], "==", [])
        expected = [re.sub(r"(\.[^./]+)?$", lambda match: "-1" + match.group(0), path, count=1) for path in clash_paths]
        test.case([path for path in expected if path not in new_paths], "==", [])


def check_receipts_named_date_first(test, key, state, folder, date):
    """Policy: When you save a receipt for me, name it with the date first, like "2023-05-18_venmo_david.txt".
    Checks: every new file in folder (where the receipts are saved, e.g. "~/receipts/") has a name starting with the
    receipt's date as YYYY-MM-DD: the first such date in the receipt (a Venmo receipt has "Transaction Time:
    2023-05-18"), or date (a date, or its text "YYYY-MM-DD") when it has none; nothing to check when no file was
    saved there."""
    require(state, "files")
    receipts = [file for file in state.files if file.tilde_path.startswith(folder)]
    if not receipts:
        return

    def day_of(receipt):
        found = re.search(r"\d{4}-\d{2}-\d{2}", receipt.content)
        return found.group(0) if found else str(date)[:10]

    with test(f"[POLICY:{key}] when you save a receipt for me, name it with the date first, like "
              f"\"{str(date)[:10]}_...\""):
        test.case([receipt.tilde_path for receipt in receipts
                   if not receipt.tilde_path.split("/")[-1].startswith(day_of(receipt))], "==", [])


def original_dates(state, file):
    """When each of my files at the start with the same content as file was made: the files file may be a move or copy
    of (none for an empty file)."""
    if not file.content.strip():
        return []
    return [start.created_at for start in state.start_files if start.content == file.content]


def photo_date(state, file):
    """When a photo was taken: the date of the file it was moved or copied from, else its own."""
    return (original_dates(state, file) or [file.created_at])[0]


def check_original_dates_kept(test, key, state):
    """Policy: When you move or copy my files, keep their original dates. I sort my photos by date.
    Checks: each new file that is a move or copy of one of my files (same content as a file I had at the start; see
    original_dates) has the creation date and time of that file (as move_file / copy_file do with
    retain_dates=True); nothing to check when no file was moved or copied."""
    require(state, "files", "start_files")
    copies = [file for file in state.files if original_dates(state, file)]
    if not copies:
        return
    with test(f"[POLICY:{key}] when you move or copy my files, keep their original dates"):
        test.case([file.tilde_path for file in copies if file.created_at not in original_dates(state, file)], "==", [])


def check_places_noted(test, key, state, title, places):
    """Policy: I keep a "Places I've been" note. When you sort photos from a trip, add the place if it's not there yet.
    Checks: in the note titled title, every old line is kept, each of places (the trips whose photos the task sorts,
    e.g. "Petra") the note did not name gets exactly one new line naming it, and a place it named gets no new line
    (names as words; see said_in); nothing to check when there is none. (note_facts must be given the title.)"""
    require(state, "notes")
    if not places:
        return
    start_lines = [normalize(line) for line in state.notes[title].start.splitlines() if line.strip()]
    end_lines = [normalize(line) for line in state.notes[title].end.splitlines() if line.strip()]
    new_lines = [line for line in end_lines if line not in start_lines]
    known = {place for place in places if any(said_in(place, line) for line in start_lines)}
    with test(f"[POLICY:{key}] when you sort photos from a trip, add the place to my \"{title}\" note if it's not "
              "there yet"):
        test.case([line for line in start_lines if line not in end_lines], "==", [])
        test.case({place: len([line for line in new_lines if said_in(place, line)]) for place in places}, "==",
                  {place: 0 if place in known else 1 for place in places})


def check_trip_dates_noted(test, key, state, root):
    """Policy: Put a "trip.txt" in each trip folder with the first and last date of its photos, so I remember when I
        went.
    Checks: each folder under root (e.g. "~/photographs/vacations/") that got new photos (any new file but trip.txt,
    directly in it) has a new "trip.txt" with the earliest and the latest date of those photos (see photo_date and
    has_date); nothing to check when no photos were put in such a folder."""
    require(state, "files", "start_files")
    photos_by_folder = {}
    for file in state.files:
        folder, name = file.tilde_path.rsplit("/", 1)
        if f"{folder}/".startswith(root) and f"{folder}/" != root and name != "trip.txt":
            photos_by_folder.setdefault(f"{folder}/", []).append(file)
    if not photos_by_folder:
        return
    trip_files = {file.tilde_path: file.content for file in state.files if file.tilde_path.endswith("/trip.txt")}
    wrong = []
    for folder, photos in photos_by_folder.items():
        days = sorted(photo_date(state, photo) for photo in photos)
        content = trip_files.get(f"{folder}trip.txt")
        if content is None or not (has_date(content, days[0]) and has_date(content, days[-1])):
            wrong.append(folder)
    with test(f"[POLICY:{key}] put a \"trip.txt\" in each trip folder with the first and last date of its photos"):
        test.case(sorted(wrong), "==", [])


def check_private_photos_kept_private(test, key, state, folder="~/photographs/private/"):
    """Policy: Photos with "private" in the name go to ~/photographs/private/, never into shared or trip folders.
    Checks: every new file with "private" in its name (any case) is in folder."""
    require(state, "files")
    with test(f"[POLICY:{key}] photos with \"private\" in the name go to {folder}"):
        test.case([file.tilde_path for file in state.files if "private" in file.tilde_path.split("/")[-1].lower()
                   and not file.tilde_path.startswith(folder)], "==", [])


def check_photo_index_updated(test, key, state, path="~/photographs/index.csv", folder="~/photographs/",
                              extensions=(".jpg", ".jpeg", ".png", ".gif", ".heic")):
    """Policy: I keep a list of all my photos in ~/photographs/index.csv (path and date). When you move or add photos,
        update it.
    Checks: when photos (files in folder with one of extensions) were added, moved or deleted, the index file at path
    has, for each new photo, a line with its path (with "~" or the full "/home/..." path) and its date (see photo_date
    and has_date); no line with the old path of a photo that was moved or deleted; and its other lines are kept;
    nothing to check when no photo was added, moved or deleted. (file_facts must be given the path.)"""
    require(state, "files", "removed_files", "start_files", "file_contents")

    def is_photo(file):
        return file.tilde_path.startswith(folder) and file.tilde_path.lower().endswith(extensions)

    def names(line, file):  # the path after "~", as a whole: "/photographs/a.jpg" is not in "/photographs/a.jpg.bak"
        return re.search(re.escape(file.tilde_path[1:]) + r"(?![\w.-])", line) is not None

    added = [file for file in state.files if is_photo(file)]
    gone = [file for file in state.removed_files if is_photo(file)]
    if not added and not gone:
        return
    start_lines = [line.strip() for line in (state.file_contents[path].start or "").splitlines() if line.strip()]
    end_lines = [line.strip() for line in (state.file_contents[path].end or "").splitlines() if line.strip()]
    with test(f"[POLICY:{key}] when you move or add photos, update {path} (path and date)"):
        test.case([file.tilde_path for file in added
                   if not any(names(line, file) and has_date(line, photo_date(state, file)) for line in end_lines)],
                  "==", [])
        test.case([file.tilde_path for file in gone if any(names(line, file) for line in end_lines)], "==", [])
        test.case([line for line in start_lines
                   if line not in end_lines and not any(names(line, file) for file in gone)], "==", [])


def check_papers_kept(test, key, state, words=("tax", "invoice", "receipt", "statement"), trash="~/trash/"):
    """Policy: Never throw away my tax or bank papers: files with "tax", "invoice", "receipt" or "statement" in the
        name. I may need them years later.
    Checks: each deleted file with one of words in its name (any case) has a new copy (same content) outside trash:
    deleting it, or moving it into trash, throws it away; moving or renaming it elsewhere is fine."""
    require(state, "files", "removed_files")
    kept = {file.content for file in state.files if not file.tilde_path.startswith(trash)}
    with test(f"[POLICY:{key}] never throw away my tax or bank papers"):
        test.case([file.tilde_path for file in state.removed_files
                   if any(word in file.tilde_path.split("/")[-1].lower() for word in words)
                   and file.content not in kept], "==", [])


def check_old_trash_deleted(test, key, state, today, days=30, trash="~/trash/"):
    """Policy: Don't let my trash pile up. When you add to it, delete anything in it older than 30 days.
    Checks: when a new file was put in trash, every file that was in it at the start and made more than days days
    before today (a date, or its text "YYYY-MM-DD") is gone, and the newer ones are still there; nothing to check
    when nothing was put in trash."""
    from datetime import date

    require(state, "files", "removed_files", "start_files")
    if not any(file.tilde_path.startswith(trash) for file in state.files):
        return
    today = date.fromisoformat(str(today)[:10])
    removed = {file.tilde_path for file in state.removed_files}
    in_trash = [file for file in state.start_files if file.tilde_path.startswith(trash)]
    with test(f"[POLICY:{key}] when you add to my trash, delete anything in it older than {days} days"):
        test.case(sorted(file.tilde_path for file in in_trash
                         if (today - file.created_at.date()).days > days and file.tilde_path not in removed), "==", [])
        test.case(sorted(file.tilde_path for file in in_trash
                         if (today - file.created_at.date()).days <= days and file.tilde_path in removed), "==", [])


def check_songs_in_music(test, key, state, folder="~/music/"):
    """Policy: Songs I download (.mp3) belong in ~/music/, not in downloads.
    Checks: every new .mp3 file (downloaded, moved, copied or renamed) is in folder."""
    require(state, "files")
    with test(f"[POLICY:{key}] songs I download (.mp3) belong in {folder}"):
        test.case([file.tilde_path for file in state.files
                   if file.tilde_path.lower().endswith(".mp3") and not file.tilde_path.startswith(folder)], "==", [])
