"""A transparent deterministic heuristic. Swap with OR-Tools in a future iteration."""
from .models import Entry, Schedule
from .validator import DAYS, PERIODS, DEFAULT_LUNCH_PERIOD, validate, occupied, group_conflict, parent_group


def _candidate_slots(req, teacher=None, existing_entries=None, lunch_period=DEFAULT_LUNCH_PERIOD):
    if req.locked_slot:
        parts = str(req.locked_slot).split("-")
        if len(parts) != 2 or parts[0] not in DAYS:
            return []
        try:
            period = int(parts[1])
        except ValueError:
            return []
        if period not in PERIODS or period + req.block_size - 1 > 8 or lunch_period in range(period, period + req.block_size):
            return []
        return [(parts[0], period)]
    slots = [(day, p) for day in DAYS for p in PERIODS if p + req.block_size - 1 <= 8 and lunch_period not in range(p, p + req.block_size)]
    if not teacher and not existing_entries:
        return slots

    preferred_set = set(teacher.preferred) if teacher else set()
    cohort_days = set()
    cohort_slots_by_day = {}
    same_course_days = set()
    req_base_course = req.course.split(" [", 1)[0]
    if existing_entries:
        base_cohort = parent_group(req.cohort)
        for e in existing_entries:
            if e.cohort == req.cohort or parent_group(e.cohort) == base_cohort:
                cohort_days.add(e.day)
                cohort_slots_by_day.setdefault(e.day, []).extend(range(e.period, e.period + e.length))
            if e.cohort == req.cohort and e.course.split(" [", 1)[0] == req_base_course:
                same_course_days.add(e.day)

    def score_slot(slot):
        day, period = slot
        slot_periods = range(period, period + req.block_size)
        score = 0
        # Strongly prefer spreading repeated meetings of the same course across different days,
        # while allowing same-day fallback when a course requires >5 meetings/week.
        if day in same_course_days:
            score += 1000
        # Give high priority to teacher preferred slots (negative is better)
        if any(f"{day}-{p}" in preferred_set for p in slot_periods):
            score -= 100
        # If cohort already has meetings this day, prefer adjacent slots to minimize gaps
        if day in cohort_days:
            existing_p = cohort_slots_by_day.get(day, [])
            if existing_p:
                min_p, max_p = min(existing_p), max(existing_p)
                dist = min(abs(period - max_p), abs(min_p - (period + req.block_size)))
                if dist <= 1:
                    score -= 15
                else:
                    score += dist * 2
        # Slight penalty for early period 1 unless preferred
        if period == 1 and not any(f"{day}-{p}" in preferred_set for p in slot_periods):
            score += 2
        return score

    return sorted(slots, key=score_slot)


def generate(requirements, rooms, instructors, locked=None, lunch_period=DEFAULT_LUNCH_PERIOD):
    """Place most constrained requirements first; each meeting is a separate entry."""
    entries = list(locked or [])
    messages = []
    teacher_by_id = {i.id: i for i in instructors}

    def can_place(candidate):
        """Partial feasibility check; full hour totals are checked after generation."""
        teacher = teacher_by_id.get(candidate.instructor)
        if teacher and any(f"{day}-{period}" in teacher.unavailable for day, period in occupied(candidate)):
            return False
        for existing in entries:
            if not set(occupied(candidate)).intersection(occupied(existing)):
                continue
            if candidate.room == existing.room or candidate.instructor == existing.instructor or group_conflict(candidate, existing):
                return False
        current_hours = sum(e.length for e in entries if e.instructor == candidate.instructor)
        return not teacher or current_hours + candidate.length <= teacher.max_hours_week

    def eligible_room_count(r):
        return len([x for x in rooms if x.room_type == r.room_type and x.capacity >= r.students and (not r.accessible_room or x.accessible)])

    ordered = sorted(requirements, key=lambda r: (eligible_room_count(r), -r.block_size, -r.hours))
    for req in ordered:
        if req.block_size <= 0 or req.hours <= 0:
            messages.append(f"Invalid hours/block size for {req.course} ({req.cohort}). Hours and block size must be positive.")
            continue
        if req.hours % req.block_size != 0:
            messages.append(f"{req.course} ({req.cohort}): required hours ({req.hours}) must be divisible by block size ({req.block_size}).")
            continue
        placed_hours = sum(e.length for e in entries if e.requirement_id == req.id)
        remaining = req.hours - placed_hours
        if remaining <= 0:
            continue
        teacher = teacher_by_id.get(req.instructor)
        while remaining >= req.block_size:
            placed = False
            for day, period in _candidate_slots(req, teacher=teacher, existing_entries=entries, lunch_period=lunch_period):
                for room in rooms:
                    if room.room_type != req.room_type or room.capacity < req.students or (req.accessible_room and not room.accessible):
                        continue
                    candidate = Entry(req.id, req.course, req.cohort, req.instructor, room.id, day, period, req.block_size)
                    if can_place(candidate):
                        entries.append(candidate)
                        placed = True
                        break
                if placed:
                    break
            if not placed:
                messages.append(f"Could not place {req.course} for {req.cohort}. Check rooms, availability or required hours.")
                break
            remaining -= req.block_size
    errors = validate(entries, requirements, rooms, instructors, lunch_period=lunch_period)
    return Schedule(entries, "FEASIBLE" if not errors else "INFEASIBLE", messages + errors)
