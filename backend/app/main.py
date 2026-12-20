"""Small standard-library HTTP server for the ChronosAI demonstrator."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import re
import urllib.parse
from .sample_data import load_demo, load_demo_groups
from .solver.engine import generate
from .services import (
    quality_report,
    explain_slot,
    absent_reschedule,
    export_csv,
    export_ical,
    export_class_csv,
    export_teacher_csv,
    export_room_csv,
)
from .chatbot import answer
from .solver.models import Room, Instructor, Requirement
from .storage import save_input, load_input
from .xlsx_io import build_template, parse_upload, normalize_slot
from email.parser import BytesParser
from email.policy import default as email_policy

ROOT = Path(__file__).resolve().parents[2]
STATE = {"schedule": None, "data": None, "class_groups": [], "config": {"lunch_time": "13:00"}}
INPUT_FILE = ROOT / "data" / "department_input.json"
def current_data():
    if STATE["data"]:
        return STATE["data"]
    saved = load_input(INPUT_FILE)
    if saved:
        requirements, rooms, people, groups, config = saved
        STATE["class_groups"] = groups
        STATE["config"] = config
        return requirements, rooms, people
    reqs, rooms, people = load_demo()
    STATE["class_groups"] = load_demo_groups()
    return reqs, rooms, people


def read_data(body):
    """Convert safe JSON form data into the internal scheduling objects."""
    rooms = []
    seen_room_ids = set()
    for x in body.get("rooms", []):
        rid = str(x["id"]).strip()
        if not rid:
            raise ValueError("Every room must have an ID.")
        if rid in seen_room_ids:
            raise ValueError(f"Duplicate room ID: {rid}.")
        seen_room_ids.add(rid)
        cap = int(x["capacity"])
        if cap <= 0:
            raise ValueError(f"Room {rid} capacity must be a positive whole number.")
        rooms.append(
            Room(
                rid,
                str(x.get("name") or rid),
                str(x["room_type"]),
                cap,
                str(x.get("building", "Main")),
                bool(x.get("accessible", True)),
                str(x.get("department", "General")),
            )
        )
    people = []
    seen_teacher_ids = set()
    for x in body.get("instructors", []):
        tid = str(x["id"]).strip()
        if not tid:
            raise ValueError("Every faculty member must have an ID.")
        if tid in seen_teacher_ids:
            raise ValueError(f"Duplicate faculty ID: {tid}.")
        seen_teacher_ids.add(tid)
        max_h = int(x.get("max_hours_week", 18))
        if max_h <= 0:
            raise ValueError(f"Faculty {tid} max_hours_week must be a positive whole number.")
        people.append(
            Instructor(
                tid,
                str(x["name"]),
                max_h,
                [normalize_slot(s) for s in x.get("unavailable", []) if str(s).strip()],
                [normalize_slot(s) for s in x.get("preferred", []) if str(s).strip()],
            )
        )
    requirements = []
    seen_allocations = set()
    for item in body.get("requirements", []):
        alloc_type = str(item.get("allocation_type", "")).upper()
        course_lower = str(item.get("course", "")).lower()
        if not alloc_type:
            rt = str(item.get("room_type", "")).upper()
            if rt == "LAB" or re.search(r"\b(lab|laboratory|practical)\b", course_lower):
                alloc_type = "LAB"
            elif rt == "CLASSROOM" or re.search(r"\btutorial\b", course_lower):
                alloc_type = "TUTORIAL" if re.search(r"\btutorial\b", course_lower) else "CLASS"
            else:
                alloc_type = "CLASS"

        # Only treat explicitly expanded batch records (::LAB-1 or [LAB Group 1]) as single-group
        # so regular cohort names like CSE-B1 still partition normally for LAB allocations.
        is_batch = (
            "::" in str(item.get("cohort", ""))
            or " [" in str(item.get("course", ""))
        )

        if is_batch:
            groups = 1
            room_type = str(item.get("room_type") or ("LAB" if alloc_type == "LAB" else ("CLASSROOM" if alloc_type == "TUTORIAL" else "LECTURE")))
        else:
            groups, default_rt = {"CLASS": (1, "LECTURE"), "TUTORIAL": (3, "CLASSROOM"), "LAB": (2, "LAB")}.get(
                alloc_type, (1, "LECTURE")
            )
            room_type = str(item.get("room_type") or default_rt)

        students = int(item["students"])
        hours = int(item["hours"])
        block_size = int(item.get("block_size", 2 if alloc_type == "LAB" else 1))
        if students <= 0:
            raise ValueError(f"Allocation {item.get('course', '')}: student count must be positive.")
        if hours <= 0 or block_size <= 0:
            raise ValueError(f"Allocation {item.get('course', '')}: hours and block size must be positive.")
        if block_size > hours or hours % block_size != 0:
            raise ValueError(f"Allocation {item.get('course', '')}: hours ({hours}) must be divisible by block size ({block_size}).")
        course_str = str(item["course"])
        cohort_str = str(item["cohort"])
        identity = (course_str.strip().lower(), cohort_str.strip().lower(), alloc_type)
        if identity in seen_allocations:
            raise ValueError("A subject may have only one allocation of each type for an academic group.")
        seen_allocations.add(identity)

        for number in range(1, groups + 1):
            suffix = "" if groups == 1 else f" [{alloc_type} Group {number}]"
            cohort = cohort_str if groups == 1 else f"{cohort_str}::{alloc_type}-{number}"
            req_id = f"{item['id']}-{number}" if groups > 1 else str(item["id"])
            requirements.append(
                Requirement(
                    req_id,
                    course_str + suffix,
                    cohort,
                    str(item["instructor"]),
                    -(-students // groups),
                    hours,
                    block_size,
                    room_type,
                    bool(item.get("accessible_room", False)),
                    allocation_type=alloc_type,
                )
            )
    if not rooms or not people or not requirements:
        raise ValueError("Add at least one classroom, teacher and class requirement.")
    instructor_ids = {x.id for x in people}
    if any(x.instructor not in instructor_ids for x in requirements):
        raise ValueError("Every class requirement must be linked to a teacher.")
    return requirements, rooms, people


def lunch_period():
    value = STATE["config"].get("lunch_time", "13:00")
    return (int(value[:2]) - 9) + 1


class Handler(SimpleHTTPRequestHandler):
    def _send_json(self, value, status=200):
        raw = json.dumps(value, default=lambda x: x.__dict__).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        query = urllib.parse.parse_qs(parsed_url.query)

        if path == "/api/health":
            return self._send_json({"status": "ok", "project": "ChronosAI"})

        if path == "/api/demo":
            if query.get("reset", ["0"])[0] in ("1", "true"):
                STATE["data"] = None
                STATE["schedule"] = None
                demo_reqs, demo_rooms, demo_people = load_demo()
                demo_groups = load_demo_groups()
                STATE["class_groups"] = demo_groups
                STATE["config"] = {"lunch_time": "13:00"}
                save_input(INPUT_FILE, demo_reqs, demo_rooms, demo_people, demo_groups, STATE["config"])
                return self._send_json(
                    {"requirements": demo_reqs, "rooms": demo_rooms, "instructors": demo_people, "class_groups": demo_groups, "config": STATE["config"]}
                )
            reqs, rooms, people = current_data()
            groups = STATE["class_groups"] or load_demo_groups()
            return self._send_json(
                {"requirements": reqs, "rooms": rooms, "instructors": people, "class_groups": groups, "config": STATE["config"]}
            )

        if path == "/api/data":
            reqs, rooms, people = current_data()
            groups = STATE["class_groups"] or load_demo_groups()
            return self._send_json(
                {"requirements": reqs, "rooms": rooms, "instructors": people, "class_groups": groups, "config": STATE["config"]}
            )

        if path == "/api/template.xlsx":
            raw = build_template()
            self.send_response(200); self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", 'attachment; filename="chronosai_input_template.xlsx"'); self.send_header("Content-Length", str(len(raw))); self.end_headers()
            return self.wfile.write(raw)

        reqs, rooms, people = current_data()

        if path == "/api/generate":
            STATE["schedule"] = generate(reqs, rooms, people, lunch_period=lunch_period())
            return self._send_json(
                {
                    "schedule": STATE["schedule"],
                    "quality": quality_report(STATE["schedule"].entries, reqs, rooms, people, lunch_period=lunch_period()),
                }
            )
        if path == "/api/export/csv":
            if not STATE["schedule"]:
                return self._send_json({"error": "Generate timetable first"}, 400)
            raw = export_csv(STATE["schedule"].entries).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", 'attachment; filename="timetable_master.csv"')
            self.end_headers()
            return self.wfile.write(raw)
        if path == "/api/export/ical":
            if not STATE["schedule"]:
                return self._send_json({"error": "Generate timetable first"}, 400)
            raw = export_ical(STATE["schedule"].entries).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/calendar")
            self.send_header("Content-Disposition", 'attachment; filename="timetable.ics"')
            self.end_headers()
            return self.wfile.write(raw)
        if path.startswith("/api/export/class/"):
            if not STATE["schedule"]:
                return self._send_json({"error": "Generate timetable first"}, 400)
            target = urllib.parse.unquote(path[len("/api/export/class/") :])
            raw = export_class_csv(STATE["schedule"].entries, target).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", f'attachment; filename="class_{target}.csv"')
            self.end_headers()
            return self.wfile.write(raw)
        if path.startswith("/api/export/teacher/"):
            if not STATE["schedule"]:
                return self._send_json({"error": "Generate timetable first"}, 400)
            target = urllib.parse.unquote(path[len("/api/export/teacher/") :])
            raw = export_teacher_csv(STATE["schedule"].entries, target).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", f'attachment; filename="teacher_{target}.csv"')
            self.end_headers()
            return self.wfile.write(raw)
        if path.startswith("/api/export/room/"):
            if not STATE["schedule"]:
                return self._send_json({"error": "Generate timetable first"}, 400)
            target = urllib.parse.unquote(path[len("/api/export/room/") :])
            raw = export_room_csv(STATE["schedule"].entries, target).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", f'attachment; filename="room_{target}.csv"')
            self.end_headers()
            return self.wfile.write(raw)
        if path.startswith("/api/explain/"):
            if not STATE["schedule"]:
                return self._send_json({"error": "Generate timetable first"}, 400)
            try:
                idx = int(path.rsplit("/", 1)[-1])
                if 0 <= idx < len(STATE["schedule"].entries):
                    return self._send_json(explain_slot(STATE["schedule"].entries[idx], reqs, rooms, people))
                return self._send_json({"error": "Invalid slot index"}, 400)
            except ValueError:
                return self._send_json({"error": "Invalid index"}, 400)
        if path.startswith("/api/absence/"):
            if not STATE["schedule"]:
                return self._send_json({"error": "Generate timetable first"}, 400)
            ident = urllib.parse.unquote(path[len("/api/absence/") :])
            result, diff = absent_reschedule(STATE["schedule"], ident, reqs, rooms, people, lunch_period=lunch_period())
            return self._send_json({"schedule": result, "diff": diff})
        if parsed_url.path in ("/", "/index.html"):
            self.path = "/frontend/index.html"
        return super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            if self.path == "/api/import.xlsx":
                raw = self.rfile.read(length)
                ctype = self.headers.get("Content-Type", "")
                if "multipart/form-data" not in ctype.lower():
                    raise ValueError("Upload could not be read.")
                msg = BytesParser(policy=email_policy).parsebytes(
                    f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode() + raw
                )
                content = None
                if msg.is_multipart():
                    for part in msg.iter_parts():
                        if part.get_filename():
                            content = part.get_payload(decode=True)
                            break
                if content is None:
                    raise ValueError("Choose an .xlsx file to upload.")
                return self._send_json({"data": parse_upload(content), "message": "Workbook validated. Review the preview, then confirm import."})
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/data":
                STATE["data"] = read_data(body)
                STATE["schedule"] = None
                STATE["class_groups"] = list(body.get("class_groups", []))
                config = body.get("config", {})
                time = str(config.get("lunch_time", "13:00"))
                if not re.match(r"^(09|10|11|12|13|14|15|16):00$", time): raise ValueError("Lunch time must be on the hour from 09:00 to 16:00.")
                STATE["config"] = {"lunch_time": time}
                save_input(INPUT_FILE, *STATE["data"], STATE["class_groups"], STATE["config"])
                return self._send_json({"message": "Input data saved. Generate the timetable when ready."})
            if self.path == "/api/chat":
                reqs, rooms, people = current_data()
                reply = answer(
                    str(body.get("message", "")),
                    (STATE["schedule"].entries if STATE["schedule"] else []),
                    people,
                    rooms,
                    STATE["config"].get("lunch_time", "13:00"),
                    requirements=reqs,
                )
                return self._send_json({"reply": reply})
            return self._send_json({"error": "Not found"}, 404)
        except (ValueError, json.JSONDecodeError) as e:
            return self._send_json({"error": str(e) or "Invalid JSON"}, 400)


if __name__ == "__main__":
    import os

    os.chdir(ROOT)
    port = int(os.environ.get("PORT", os.environ.get("CHRONOS_PORT", "8000")))
    host = os.environ.get("HOST", "0.0.0.0")
    print(f"Chronos running at http://{host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
