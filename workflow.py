"""Хранилище и правила обработки заявок."""

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

DB = Path(__file__).with_name("techexp.sqlite3")
AREAS = ("ИТ", "Инженерия", "Образование")
REVIEW_PERIOD = 3 * 24 * 60 * 60
STATUS = {
    "SUBMITTED": "Подана", "DISTRIBUTED": "На экспертизе",
    "PASSED_THRESHOLD": "Порог пройден", "IN_TOP_N": "В рейтинге",
    "APPROVED": "Грант одобрен", "REJECTED": "Отклонена",
    "REPORT_SUBMITTED": "Отчёт ожидает прочтения", "REPORT_READ": "Отчёт прочитан",
}


def connect():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize():
    with closing(connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS contest (id INTEGER PRIMARY KEY CHECK (id = 1), deadline REAL);
            INSERT OR IGNORE INTO contest (id) VALUES (1);
            CREATE TABLE IF NOT EXISTS experts (
                id TEXT PRIMARY KEY, area TEXT NOT NULL, available INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS applications (
                id TEXT PRIMARY KEY, applicant TEXT NOT NULL, title TEXT NOT NULL,
                description TEXT NOT NULL, area TEXT NOT NULL, submitted_at REAL NOT NULL,
                status TEXT NOT NULL, final_score REAL
            );
            CREATE TABLE IF NOT EXISTS assignments (
                id TEXT PRIMARY KEY, application TEXT NOT NULL REFERENCES applications(id),
                expert TEXT NOT NULL REFERENCES experts(id), due REAL NOT NULL,
                status TEXT NOT NULL, UNIQUE (application, expert)
            );
            CREATE TABLE IF NOT EXISTS scores (
                assignment TEXT PRIMARY KEY REFERENCES assignments(id),
                value INTEGER NOT NULL CHECK (value BETWEEN 0 AND 10), comment TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY, application TEXT UNIQUE NOT NULL REFERENCES applications(id),
                content TEXT NOT NULL, submitted_at REAL NOT NULL, read_at REAL
            );
        """)
        db.executemany("INSERT OR IGNORE INTO experts (id, area) VALUES (?, ?)",
                       [(f"expert{area_index * 4 + index + 1}", area)
                        for area_index, area in enumerate(AREAS) for index in range(4)])


def require(condition, message):
    if not condition:
        raise ValueError(message)


def deadline(db):
    return db.execute("SELECT deadline FROM contest WHERE id = 1").fetchone()[0]


def schedule(db, now):
    cutoff = deadline(db)
    if cutoff is None or now < cutoff:
        return
    db.execute("UPDATE assignments SET status = 'EXPIRED' WHERE status = 'ASSIGNED' AND due <= ?", (now,))
    apps = db.execute("SELECT * FROM applications WHERE status IN ('SUBMITTED', 'DISTRIBUTED') "
                      "ORDER BY submitted_at, id").fetchall()
    for app in apps:
        active = db.execute("SELECT count(*) FROM assignments WHERE application = ? AND status <> 'EXPIRED'",
                            (app["id"],)).fetchone()[0]
        needed = 3 - active
        if needed <= 0:
            continue
        candidates = db.execute("""
            SELECT e.id FROM experts e
            WHERE e.area = ? AND e.available = 1
              AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.application = ? AND a.expert = e.id)
            ORDER BY (SELECT count(*) FROM assignments a WHERE a.expert = e.id AND a.status = 'ASSIGNED'), e.id
            LIMIT ?
        """, (app["area"], app["id"], needed)).fetchall()
        if app["status"] == "SUBMITTED" and len(candidates) < 3:
            continue
        db.executemany("INSERT INTO assignments VALUES (?, ?, ?, ?, 'ASSIGNED')",
                       [(uuid4().hex, app["id"], expert["id"], now + REVIEW_PERIOD) for expert in candidates])
        db.execute("UPDATE applications SET status = 'DISTRIBUTED' WHERE id = ?", (app["id"],))


def rank(db):
    require(db.execute("SELECT 1 FROM applications WHERE status IN ('SUBMITTED', 'DISTRIBUTED')").fetchone()
            is None, "Дождитесь завершения распределения и экспертизы всех заявок.")
    for area in AREAS:
        candidates = db.execute("""
            SELECT id, final_score FROM applications WHERE area = ? AND status IN
                ('PASSED_THRESHOLD', 'IN_TOP_N', 'APPROVED', 'REPORT_SUBMITTED', 'REPORT_READ', 'REJECTED')
                AND (SELECT count(*) FROM scores s JOIN assignments a ON a.id = s.assignment
                     WHERE a.application = applications.id AND s.value > 6) >= 2
            ORDER BY final_score DESC, id
        """, (area,)).fetchall()
        if not candidates:
            continue
        cutoff = candidates[min(9, len(candidates) - 1)]["final_score"]
        db.executemany("UPDATE applications SET status = 'IN_TOP_N' WHERE id = ? AND status = 'PASSED_THRESHOLD'",
                       [(row["id"],) for row in candidates if row["final_score"] >= cutoff])


def change(db, user, action, fields, now):
    def field(name):
        return fields.get(name, [""])[0].strip()

    cutoff = deadline(db)
    if action == "deadline":
        require(user == "holder" and cutoff is None, "Срок приёма уже установлен или действие недоступно.")
        minutes = int(field("minutes"))
        require(0 <= minutes <= 525600, "Укажите от 0 до 525600 минут.")
        db.execute("UPDATE contest SET deadline = ? WHERE id = 1", (now + minutes * 60,))
        return
    if action == "rank":
        require(user == "holder" and cutoff is not None and now >= cutoff, "Приём заявок ещё открыт.")
        rank(db)
        return

    app_id = field("application")
    app = db.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    if action in {"submit", "edit"}:
        require(user.startswith("applicant") and (cutoff is None or now < cutoff), "Приём заявок завершён.")
        title, description, area = field("title"), field("description"), field("area")
        require(title and description and area in AREAS, "Заполните название, описание и выберите область.")
        if action == "submit":
            db.execute("INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, 'SUBMITTED', NULL)",
                       (uuid4().hex, user, title, description, area, now))
        else:
            require(app and app["applicant"] == user and app["status"] == "SUBMITTED",
                    "Редактирование заявки недоступно.")
            db.execute("UPDATE applications SET title = ?, description = ?, area = ? WHERE id = ?",
                       (title, description, area, app_id))
        return

    require(app, "Заявка не найдена.")
    status = app["status"]
    if action == "score":
        assignment = db.execute("SELECT * FROM assignments WHERE application = ? AND expert = ?",
                                (app_id, user)).fetchone()
        require(assignment and assignment["status"] == "ASSIGNED" and now < assignment["due"]
                and status == "DISTRIBUTED", "Активное назначение отсутствует.")
        value = int(field("value"))
        require(0 <= value <= 10, "Введите целую оценку от 0 до 10.")
        db.execute("INSERT INTO scores VALUES (?, ?, ?)", (assignment["id"], value, field("comment")))
        db.execute("UPDATE assignments SET status = 'SCORED' WHERE id = ?", (assignment["id"],))
        scores = db.execute("SELECT value FROM scores s JOIN assignments a ON a.id = s.assignment "
                            "WHERE a.application = ?", (app_id,)).fetchall()
        if len(scores) == 3:
            values = [row["value"] for row in scores]
            result = "PASSED_THRESHOLD" if sum(value > 6 for value in values) >= 2 else "REJECTED"
            db.execute("UPDATE applications SET status = ?, final_score = ? WHERE id = ?",
                       (result, sum(values) / 3, app_id))
        return
    if action == "decide":
        result = field("decision")
        require(user == "holder" and status == "IN_TOP_N" and result in {"APPROVED", "REJECTED"},
                "Решение по заявке недоступно.")
    elif action == "report":
        require(status == "APPROVED" and app["applicant"] == user, "Прикрепление отчёта недоступно.")
        content = field("content")
        require(content, "Введите содержимое отчёта.")
        db.execute("INSERT INTO reports VALUES (?, ?, ?, ?, NULL)", (uuid4().hex, app_id, content, now))
        result = "REPORT_SUBMITTED"
    elif action == "read":
        require(user == "holder" and status in {"REPORT_SUBMITTED", "REPORT_READ"}, "Отчёт недоступен.")
        if status == "REPORT_READ":
            return
        db.execute("UPDATE reports SET read_at = ? WHERE application = ?", (now, app_id))
        result = "REPORT_READ"
    else:
        raise ValueError("Неизвестное действие.")
    db.execute("UPDATE applications SET status = ? WHERE id = ?", (result, app_id))
