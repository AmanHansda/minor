"""Rule-based, read-only timetable help chat. No AI service or network call is used."""
import re
from collections import defaultdict
from .solver.validator import validate, group_conflict, occupied, parent_group

DAYS_MAP = {
    "mon": "Mon", "monday": "Mon",
    "tue": "Tue", "tuesday": "Tue",
    "wed": "Wed", "wednesday": "Wed",
    "thu": "Thu", "thursday": "Thu",
    "fri": "Fri", "friday": "Fri",
}

_COURSE_CODE_RE = re.compile(r"^([A-Z]{2,6}\d{2,4}[A-Z]?)\s+(.+)$", re.IGNORECASE)


def _strip_course_code(course: str) -> str:
    base = course.split(" [", 1)[0].strip()
    m = _COURSE_CODE_RE.match(base)
    return m.group(2).strip() if m else base


def _lunch_info(lunch_time: str):
    hour = int(lunch_time[:2])
    period = hour - 8
    return period, f"{lunch_time} – {hour + 1:02d}:00"


def _has_word(pattern: str, text: str) -> bool:
    return bool(re.search(r"\b" + re.escape(pattern) + r"\b", text))


def answer(message, entries, instructors, rooms, lunch_time="13:00", requirements=None):
    if not entries:
        return "Please generate the timetable first, then I can answer timetable questions."

    text = message.lower().strip()
    clean_text = re.sub(r"[^\w\s\-:]", " ", text)
    lunch_period, lunch_range = _lunch_info(lunch_time)

    # 1. Help & commands
    if any(word in text for word in ("help", "what can", "commands")):
        sample_course = _strip_course_code(entries[0].course) if entries else "Data Structures"
        sample_teacher = instructors[0].name if instructors else "Dr. Sharma"
        sample_room = rooms[0].id if rooms else "LH1"
        return (
            "Supported questions include:\n"
            f"• 'Where is {sample_course}?'\n"
            f"• '{sample_teacher} schedule' or '{instructors[0].id if instructors else 'T1'} schedule'\n"
            f"• 'Is {sample_room} free on Monday?' or 'Is {sample_room} free on Mon P2?'\n"
            f"• 'Show {parent_group(entries[0].cohort)} timetable'\n"
            "• 'When is lunch break?'\n"
            "• 'Are there any clashes or violations?'"
        )

    # 2. Lunch break query (unless asking about a specific room availability)
    mentions_room = any(_has_word(r.id.lower(), clean_text) or r.name.lower() in text for r in rooms)
    if "lunch" in text and not mentions_room:
        return f"Period {lunch_period} ({lunch_range}) is the inviolable university-wide lunch break every day from Monday to Friday."

    # 3. Feasibility / clash query
    if any(w in text for w in ("clash", "violation", "feasible", "conflict", "safe")):
        if requirements is not None:
            violations = validate(entries, requirements, rooms, instructors, lunch_period=lunch_period)
            if violations:
                return (
                    f"WARNING: The active schedule has {len(violations)} hard constraint violation(s): "
                    + "; ".join(violations[:3])
                    + (f" (and {len(violations) - 3} more)" if len(violations) > 3 else "")
                    + ". Generate a fresh timetable or adjust inputs to resolve."
                )
            return f"The active schedule contains {len(entries)} placed sessions with 0 hard violations (H1–H9 verified)."

        seen = defaultdict(list)
        conflicts = []
        for e in entries:
            for d, p in occupied(e):
                if p == lunch_period:
                    conflicts.append(f"H7 lunch violation on {d} P{p}: {e.course}")
                for key in (("room", e.room), ("teacher", e.instructor)):
                    seen[(key, d, p)].append(e.course)
        for (res, d, p), courses in seen.items():
            if len(courses) > 1:
                code = "H4" if res[0] == "room" else "H3"
                conflicts.append(f"{code} conflict on {d} P{p}: {', '.join(courses)}")
        for i, first in enumerate(entries):
            for second in entries[i + 1:]:
                if group_conflict(first, second) and set(occupied(first)).intersection(occupied(second)):
                    conflicts.append(f"H2 cohort conflict: {first.course} & {second.course}")
        if conflicts:
            return (
                f"WARNING: The active schedule has {len(conflicts)} detected hard clash(es): "
                + "; ".join(conflicts[:3])
                + (f" (and {len(conflicts) - 3} more)" if len(conflicts) > 3 else "")
                + ". Generate a fresh timetable to resolve."
            )
        return f"The active schedule contains {len(entries)} placed sessions across the weekly grid with 0 hard clashes (H2/H3/H4/H7 verified)."

    # 4. Specific room availability query (runs before course match when a room ID/name is explicitly referenced)
    if mentions_room and any(w in text for w in ("free", "available", "empty", "occupied", "busy", "room", "lab", "hall", "used")):
        # Match longest room ID/name first so LAB10 beats LAB1.
        for room in sorted(rooms, key=lambda r: max(len(r.id), len(r.name)), reverse=True):
            if _has_word(room.id.lower(), clean_text) or room.name.lower() in text:
                room_entries = [e for e in entries if e.room == room.id]
                target_day = None
                for word, day_code in DAYS_MAP.items():
                    if re.search(r"\b" + word + r"\b", clean_text):
                        target_day = day_code
                        break
                period_match = re.search(r"\b(?:period|p)[\s-]*([1-8])\b", clean_text)
                target_period = int(period_match.group(1)) if period_match else None

                if target_day and target_period:
                    if target_period == lunch_period:
                        return f"{room.name} ({room.id}) is UNAVAILABLE on {target_day} Period {target_period} ({lunch_range}) — university-wide lunch break."
                    occ = next((e for e in room_entries if e.day == target_day and e.period <= target_period < e.period + e.length), None)
                    if occ:
                        return f"{room.name} ({room.id}) is OCCUPIED on {target_day} Period {target_period} by {occ.course} ({occ.cohort})."
                    return f"{room.name} ({room.id}) is FREE on {target_day} Period {target_period}."

                if target_day:
                    day_entries = sorted([e for e in room_entries if e.day == target_day], key=lambda e: e.period)
                    if not day_entries:
                        return f"{room.name} ({room.id}) has NO classes on {target_day} and is completely FREE all day (excluding {lunch_range} lunch)."
                    used_str = ", ".join(
                        f"P{e.period}" + (f"–P{e.period + e.length - 1}" if e.length > 1 else "") + f" ({e.course})"
                        for e in day_entries
                    )
                    return f"{room.name} ({room.id}) on {target_day} is booked for: {used_str}. Other periods (excluding {lunch_range} lunch) are free."

                if not room_entries:
                    return f"{room.name} ({room.id}) has no classes scheduled and is free all week (excluding {lunch_range} lunch)."
                used = ", ".join(f"{e.day} P{e.period}" for e in sorted(room_entries, key=lambda e: (e.day, e.period)))
                return f"{room.name} ({room.id}) is booked at: {used}. Other periods (excluding {lunch_range} lunch) are free."

    # 5. Course schedule query (supports full name, course code, and name without leading code)
    matched_courses = []
    seen_courses = set()
    for e in entries:
        if e.course in seen_courses:
            continue
        seen_courses.add(e.course)
        full_lower = e.course.lower()
        base_lower = full_lower.split(" [", 1)[0].strip()
        title_lower = _strip_course_code(e.course).lower()
        code_match = _COURSE_CODE_RE.match(base_lower)
        code_lower = code_match.group(1).lower() if code_match else ""
        # Score best match so "Data Structures Lab" matches only the lab, not lecture.
        if _has_word(base_lower, clean_text) or base_lower in text:
            matched_courses.append((len(base_lower), e.course))
        elif title_lower and (_has_word(title_lower, clean_text) or title_lower in text):
            matched_courses.append((len(title_lower), e.course))
        elif code_lower and _has_word(code_lower, clean_text):
            matched_courses.append((len(code_lower), e.course))

    if matched_courses:
        max_len = max(score for score, _ in matched_courses)
        best_courses = [course for score, course in matched_courses if score == max_len]
        replies = []
        for course_title in best_courses:
            sessions = sorted([e for e in entries if e.course == course_title], key=lambda s: (s.day, s.period))
            slots_str = ", ".join(f"{s.day} Period {s.period} in {s.room} ({s.cohort})" for s in sessions)
            replies.append(f"{course_title}: {slots_str}")
        return "; ".join(replies)

    # 6. Faculty schedule query (word-boundary matching on full name, last name, and ID)
    for person in instructors:
        full = person.name.lower()
        last = full.split()[-1].replace(".", "")
        pid = person.id.lower()
        if full in text or _has_word(pid, clean_text) or (len(last) >= 3 and _has_word(last, clean_text)):
            sessions = sorted([e for e in entries if e.instructor == person.id], key=lambda e: (e.day, e.period))
            if not sessions:
                return f"{person.name} ({person.id}) has no classes scheduled in the current timetable."
            total_hours = sum(e.length for e in sessions)
            details = ", ".join(f"{e.course} on {e.day} P{e.period} ({e.room})" for e in sessions)
            return f"{person.name} ({person.id}) has {total_hours} hr(s) scheduled: {details}."

    # 7. Cohort / Academic group query
    norm_text = re.sub(r"\s+", " ", clean_text.replace("-", " ").replace("::", " ")).strip()
    base_cohorts = sorted({parent_group(e.cohort) for e in entries}, key=len, reverse=True)
    for cohort in base_cohorts:
        norm_cohort = re.sub(r"\s+", " ", cohort.lower().replace("-", " ").replace("::", " ")).strip()
        if _has_word(norm_cohort, norm_text):
            group_entries = sorted(
                [x for x in entries if x.cohort == cohort or parent_group(x.cohort) == cohort],
                key=lambda x: (x.day, x.period),
            )
            if group_entries:
                details = "; ".join(f"{x.course} - {x.day} P{x.period} ({x.room})" for x in group_entries)
                return f"{cohort}: {details}."

    if any(w in text for w in ("free", "available", "empty", "room", "lab", "hall")):
        return "Please specify a room code, for example: 'Is LAB1 free on Monday?' or 'Where is LH1 used?'."

    return "I could not match that to the active timetable. Try typing 'help' to see sample queries."
