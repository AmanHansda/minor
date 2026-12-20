import unittest
from backend.app.sample_data import load_demo
from backend.app.solver.engine import generate
from backend.app.solver.models import Entry
from backend.app.solver.validator import validate, occupied
from backend.app.services import (
    quality_report,
    absent_reschedule,
    export_csv,
    export_ical,
    export_class_csv,
    export_teacher_csv,
    export_room_csv,
)
from backend.app.chatbot import answer
from backend.app.main import read_data


class SolverTests(unittest.TestCase):
    def setUp(self):
        self.requirements, self.rooms, self.instructors = load_demo()

    def test_demo_solves_without_violations(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        self.assertEqual(schedule.status, "FEASIBLE", schedule.messages)
        self.assertEqual(validate(schedule.entries, self.requirements, self.rooms, self.instructors), [])

    def test_validator_detects_room_conflict(self):
        e1 = Entry("R1", "Data Structures", "A", "I1", "LH1", "Mon", 1, 1)
        e2 = Entry("R4", "Discrete Mathematics", "B", "I2", "LH1", "Mon", 1, 1)
        errors = validate([e1, e2], self.requirements, self.rooms, self.instructors)
        self.assertTrue(any("H4" in err for err in errors))

    def test_quality_has_required_indicators(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        report = quality_report(schedule.entries, self.requirements, self.rooms, self.instructors)
        self.assertIn("resilience_score", report)
        self.assertIn("preference_score", report)
        self.assertEqual(report["hard_violations"], 0)

    def test_chat_answers_course_question(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        response = answer("where is data structures", schedule.entries, self.instructors, self.rooms)
        self.assertIn("Data Structures", response)

    def test_input_payload_is_converted_to_domain_data(self):
        body = {
            "rooms": [{"id": "A1", "room_type": "CLASSROOM", "capacity": 60}],
            "instructors": [{"id": "T1", "name": "Dr Rao", "preferred": ["Mon-1", "Tue-2"]}],
            "requirements": [
                {
                    "id": "C1",
                    "course": "Algorithms",
                    "cohort": "CSE-5-A",
                    "instructor": "T1",
                    "students": 55,
                    "hours": 3,
                    "block_size": 1,
                    "room_type": "CLASSROOM",
                }
            ],
        }
        requirements, rooms, people = read_data(body)
        self.assertEqual((requirements[0].course, rooms[0].capacity, people[0].name), ("Algorithms", 60, "Dr Rao"))
        self.assertEqual(people[0].preferred, ["Mon-1", "Tue-2"])

    def test_tutorial_and_lab_are_expanded_into_groups(self):
        body = {
            "rooms": [{"id": "L1", "room_type": "LAB", "capacity": 30}, {"id": "C1", "room_type": "CLASSROOM", "capacity": 25}],
            "instructors": [{"id": "T1", "name": "Dr Rao", "max_hours_week": 30}],
            "requirements": [
                {
                    "id": "LAB",
                    "course": "Programming Lab",
                    "cohort": "CSE-BTech-1stYear",
                    "instructor": "T1",
                    "students": 60,
                    "hours": 2,
                    "allocation_type": "LAB",
                },
                {
                    "id": "TUT",
                    "course": "Mathematics Tutorial",
                    "cohort": "CSE-BTech-1stYear",
                    "instructor": "T1",
                    "students": 60,
                    "hours": 1,
                    "allocation_type": "TUTORIAL",
                },
            ],
        }
        requirements, _, _ = read_data(body)
        self.assertEqual(len(requirements), 5)
        self.assertEqual({x.students for x in requirements if "LAB" in x.id}, {30})
        self.assertEqual({x.students for x in requirements if "TUT" in x.id}, {20})

    def test_full_class_conflicts_with_lab_batch_but_distinct_batches_can_overlap(self):
        lecture = Entry("R1", "Lecture", "CSE-BTech-1stYear", "I1", "LH1", "Mon", 1, 1)
        lab_one = Entry("R2", "Lab One", "CSE-BTech-1stYear::LAB-1", "I2", "LAB1", "Mon", 1, 1)
        lab_two = Entry("R3", "Lab Two", "CSE-BTech-1stYear::LAB-2", "I3", "LAB2", "Mon", 1, 1)
        from backend.app.solver.validator import group_conflict

        self.assertTrue(group_conflict(lecture, lab_one))
        self.assertFalse(group_conflict(lab_one, lab_two))

    def test_lab_and_tutorial_batches_of_same_cohort_cannot_overlap(self):
        lab = Entry("R2", "Lab One", "CSE-BTech-1stYear::LAB-1", "I2", "LAB1", "Mon", 1, 1)
        tutorial = Entry("R3", "Tutorial One", "CSE-BTech-1stYear::TUTORIAL-1", "I3", "C1", "Mon", 1, 1)
        from backend.app.solver.validator import group_conflict

        self.assertTrue(group_conflict(lab, tutorial))

    def test_per_entity_exports(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        class_csv = export_class_csv(schedule.entries, "CSE-S3-A")
        self.assertIn("Data Structures", class_csv)
        teacher_csv = export_teacher_csv(schedule.entries, "I1")
        self.assertIn("I1", teacher_csv)
        room_csv = export_room_csv(schedule.entries, "LH1")
        self.assertIn("LH1", room_csv)

    def test_generated_schedule_never_has_room_overlap(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        by_room = {}
        for entry in schedule.entries:
            for day, period in occupied(entry):
                key = (entry.room, day, period)
                self.assertNotIn(key, by_room, f"Room double-booking found: {key}")
                by_room[key] = entry.course

    def test_absent_reschedule_preserves_unaffected_and_reassigns_cleanly(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        self.assertEqual(schedule.status, "FEASIBLE")
        res, diff = absent_reschedule(schedule, "I1", self.requirements, self.rooms, self.instructors)
        self.assertEqual(res.status, "FEASIBLE")
        # affected_entries == number of sessions I1 had in the original schedule
        expected_affected = sum(1 for e in schedule.entries if e.instructor == "I1")
        self.assertEqual(diff["affected_entries"], expected_affected)
        self.assertGreater(diff["changed_entries"], 0)
        self.assertTrue(len(diff["substitutes"]) > 0)
        # Ensure absent instructor I1 has 0 classes in res
        self.assertFalse(any(e.instructor == "I1" for e in res.entries))
        # Ensure unaffected classes (I2, I3, I4) remained locked
        original_kept = [e for e in schedule.entries if e.instructor != "I1"]
        res_kept = [e for e in res.entries if e in original_kept]
        self.assertEqual(len(res_kept), len(original_kept))

    def test_read_data_preserves_room_types_on_resave(self):
        body = {
            "rooms": [r.__dict__ for r in self.rooms],
            "instructors": [i.__dict__ for i in self.instructors],
            "requirements": [r.__dict__ for r in self.requirements]
        }
        reqs1, _, _ = read_data(body)
        self.assertEqual(len(reqs1), len(self.requirements))
        lab_reqs = [r for r in reqs1 if "Lab" in r.course]
        for lr in lab_reqs:
            self.assertEqual(lr.room_type, "LAB")

        # Second save must not turn LAB into LECTURE or double-expand
        body2 = {
            "rooms": [r.__dict__ for r in self.rooms],
            "instructors": [i.__dict__ for i in self.instructors],
            "requirements": [r.__dict__ for r in reqs1]
        }
        reqs2, _, _ = read_data(body2)
        self.assertEqual(len(reqs2), len(self.requirements))
        for lr in [r for r in reqs2 if "Lab" in r.course]:
            self.assertEqual(lr.room_type, "LAB")

    def test_chat_answers_various_questions(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        # Lunch query
        ans_lunch = answer("when is lunch break?", schedule.entries, self.instructors, self.rooms)
        self.assertIn("lunch break", ans_lunch.lower())
        # Clashes query
        ans_clash = answer("are there any clashes?", schedule.entries, self.instructors, self.rooms)
        self.assertIn("0 hard clashes", ans_clash)
        # Instructor query by ID
        ans_id = answer("I1 schedule", schedule.entries, self.instructors, self.rooms)
        self.assertIn("Dr. Sharma", ans_id)
        # Specific room availability query
        ans_room = answer("is LAB1 free on Monday period 1?", schedule.entries, self.instructors, self.rooms)
        self.assertIn("LAB1", ans_room)

    def test_ical_export_rfc_compliance(self):
        schedule = generate(self.requirements, self.rooms, self.instructors)
        ical = export_ical(schedule.entries)
        self.assertIn("BEGIN:VCALENDAR", ical)
        self.assertIn("END:VCALENDAR", ical)
        self.assertIn("RRULE:FREQ=WEEKLY", ical)
        for e in schedule.entries:
            if e.day == "Mon":
                self.assertIn("DTSTART:20260105T", ical)
            elif e.day == "Tue":
                self.assertIn("DTSTART:20260106T", ical)
            elif e.day == "Wed":
                self.assertIn("DTSTART:20260107T", ical)

    def test_build_four_year_dataset_is_feasible(self):
        from tools.build_four_year_dataset import build_dataset
        from backend.app import xlsx_io, main
        groups, rooms, faculty, allocations = build_dataset()
        original = dict(xlsx_io.SAMPLES)
        blob = xlsx_io.build_template(samples={"Groups": groups, "Rooms": rooms, "Faculty": faculty, "Allocations": allocations, "Configuration": [["13:00"]]})
        self.assertEqual(xlsx_io.SAMPLES, original)
        data = xlsx_io.parse_upload(blob)
        reqs, rms, ppl = main.read_data(data)
        sched = generate(reqs, rms, ppl, lunch_period=5)
        self.assertEqual(sched.status, "FEASIBLE")

    def test_build_full_week_dataset_is_feasible(self):
        from tools.build_full_week_dataset import build_full_week_dataset
        from backend.app import xlsx_io, main
        groups, rooms, faculty, allocations, config = build_full_week_dataset()
        original = dict(xlsx_io.SAMPLES)
        blob = xlsx_io.build_template(
            samples={"Groups": groups, "Rooms": rooms, "Faculty": faculty, "Allocations": allocations, "Configuration": config},
            extra_headers={"Allocations": ["room_type"]},
        )
        self.assertEqual(xlsx_io.SAMPLES, original)
        data = xlsx_io.parse_upload(blob)
        reqs, rms, ppl = main.read_data(data)
        sched = generate(reqs, rms, ppl, lunch_period=5)
        self.assertEqual(sched.status, "FEASIBLE")
        self.assertEqual(sum(e.length for e in sched.entries), 70)
        # Verify all 6 rooms (lecture halls, classrooms, and labs) are utilized.
        self.assertEqual({e.room for e in sched.entries}, {"LH1", "LH2", "CR1", "CR2", "LAB1", "LAB2"})
        q = quality_report(sched.entries, reqs, rms, ppl, lunch_period=5)
        self.assertEqual(q["gaps"], 0)

    def test_absent_reschedule_infeasible_when_no_substitute_has_capacity(self):
        from backend.app.solver.models import Room, Instructor, Requirement
        reqs = [Requirement("R1", "Solo", "C1", "T1", 20, 3, 1, "LECTURE")]
        rooms = [Room("H1", "Hall", "LECTURE", 30, "A")]
        people = [Instructor("T1", "Dr Solo", 18), Instructor("T2", "Dr Full", 2)]
        sched = generate(reqs, rooms, people)
        res, diff = absent_reschedule(sched, "T1", reqs, rooms, people)
        self.assertEqual(res.status, "INFEASIBLE")
        self.assertEqual(diff["substitutes"], [])
        self.assertEqual(len(diff["unassigned"]), 1)
        self.assertFalse(any(e.instructor == "T1" for e in res.entries))

    def test_chatbot_edge_cases_and_full_validation(self):
        from backend.app.solver.models import Room, Instructor, Requirement
        reqs = [
            Requirement("R1", "CS301 Data Structures", "CSE-S3-A", "T1", 60, 2, 1, "LECTURE"),
            Requirement("R2", "CS308 Data Structures Lab", "CSE-S3-A", "T1", 60, 2, 2, "LAB"),
        ]
        rooms = [
            Room("LH1", "Lecture Hall 1", "LECTURE", 80, "A"),
            Room("LAB1", "Lab 1", "LAB", 60, "A"),
            Room("LAB10", "Lab 10", "LAB", 60, "A"),
        ]
        people = [Instructor("T1", "Dr. Alan Turing", 18)]
        sched = generate(reqs, rooms, people, lunch_period=5)
        self.assertIn("Data Structures", answer("Where is Data Structures?", sched.entries, people, rooms, "13:00", requirements=reqs))
        lab_ans = answer("Where is Data Structures Lab?", sched.entries, people, rooms, "13:00", requirements=reqs)
        self.assertIn("CS308 Data Structures Lab", lab_ans)
        self.assertNotIn("CS301 Data Structures:", lab_ans)
        self.assertIn("Dr. Alan Turing", answer("T1?", sched.entries, people, rooms, "13:00", requirements=reqs))
        self.assertIn("lunch break", answer("Is LH1 free on Monday period 5?", sched.entries, people, rooms, "13:00", requirements=reqs).lower())
        self.assertIn("LAB10", answer("Is LAB10 free on Monday?", sched.entries, people, rooms, "13:00", requirements=reqs))
        self.assertIn("H1–H9 verified", answer("Are there any clashes?", sched.entries, people, rooms, "13:00", requirements=reqs))
        # Missing entry must be caught when requirements are passed.
        broken_ans = answer("Are there any clashes?", sched.entries[:1], people, rooms, "13:00", requirements=reqs)
        self.assertIn("WARNING", broken_ans)
        # Custom lunch time respected in room availability response.
        self.assertIn("12:00", answer("Is LAB1 free on Monday?", sched.entries, people, rooms, "12:00", requirements=reqs))

    def test_engine_handles_odd_block_and_six_hour_course(self):
        from backend.app.solver.models import Room, Instructor, Requirement
        odd = generate([Requirement("R1", "Odd Lab", "C1", "T1", 20, 3, 2, "LAB")], [Room("L1", "Lab", "LAB", 30, "A")], [Instructor("T1", "Dr X")])
        self.assertEqual(odd.status, "INFEASIBLE")
        self.assertEqual(sum(e.length for e in odd.entries), 0)
        six_h = generate([Requirement("R1", "Heavy Course", "C1", "T1", 20, 6, 1, "LECTURE")], [Room("H1", "Hall", "LECTURE", 30, "A")], [Instructor("T1", "Dr X")])
        self.assertEqual(six_h.status, "FEASIBLE")
        self.assertEqual(sum(e.length for e in six_h.entries), 6)

    def test_read_data_and_export_prefix_edge_cases(self):
        reqs, _, _ = read_data({
            "rooms": [{"id": "L1", "room_type": "LAB", "capacity": 30}, {"id": "H1", "room_type": "LECTURE", "capacity": 60}],
            "instructors": [{"id": "T1", "name": "Dr X", "unavailable": ["mon-1"]}],
            "requirements": [
                {"id": "R1", "course": "OS Lab", "cohort": "CSE-B1", "instructor": "T1", "students": 60, "hours": 2, "allocation_type": "LAB"},
                {"id": "R2", "course": "Matlab Modeling", "cohort": "CSE-B1", "instructor": "T1", "students": 60, "hours": 2, "room_type": "LECTURE"},
            ],
        })
        self.assertEqual(len([r for r in reqs if r.cohort.startswith("CSE-B1::LAB-")]), 2)
        matlab = next(r for r in reqs if "Matlab" in r.course)
        self.assertEqual(matlab.allocation_type, "CLASS")
        # Duplicate room ID rejected
        with self.assertRaises(ValueError):
            read_data({
                "rooms": [{"id": "H1", "room_type": "LECTURE", "capacity": 60}, {"id": "H1", "room_type": "LAB", "capacity": 30}],
                "instructors": [{"id": "T1", "name": "Dr X"}],
                "requirements": [{"id": "R1", "course": "Algo", "cohort": "C1", "instructor": "T1", "students": 30, "hours": 2}],
            })
        # export_class_csv must not mix CSE-S3 with CSE-S3-A
        e1 = Entry("R1", "Math", "CSE-S3", "T1", "H1", "Mon", 1, 1)
        e2 = Entry("R2", "DSA", "CSE-S3-A", "T1", "H1", "Mon", 2, 1)
        csv_s3 = export_class_csv([e1, e2], "CSE-S3")
        self.assertIn("Math", csv_s3)
        self.assertNotIn("DSA", csv_s3)

    def test_xlsx_boolean_cells_and_absolute_targets_and_validation(self):
        import io, zipfile
        from backend.app import xlsx_io
        xlsx_bytes = xlsx_io.build_template()
        patched = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zin, zipfile.ZipFile(patched, "w") as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename == "xl/_rels/workbook.xml.rels":
                    raw = raw.replace(b'Target="worksheets/', b'Target="/xl/worksheets/')
                if item.filename == "xl/worksheets/sheet2.xml":
                    raw = raw.replace(b'<c r="G2" t="inlineStr"><is><t>TRUE</t></is></c>', b'<c r="G2" t="b"><v>0</v></c>')
                if item.filename == "xl/worksheets/sheet3.xml":
                    raw = raw.replace(b'Wed-2', b'wed-2')
                if item.filename == "xl/worksheets/sheet4.xml":
                    raw = raw.replace(b'<c r="H2" t="inlineStr"><is><t>FALSE</t></is></c>', b'<c r="H2" t="b"><v>1</v></c>')
                zout.writestr(item, raw)
        parsed = xlsx_io.parse_upload(patched.getvalue())
        self.assertFalse(parsed["rooms"][0]["accessible"])
        self.assertTrue(parsed["requirements"][0]["accessible_room"])
        self.assertEqual(parsed["instructors"][0]["unavailable"], ["Wed-2"])


if __name__ == "__main__":
    unittest.main()
