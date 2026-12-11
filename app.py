"""Локальное веб-приложение «ДайДенег»."""

import html
import secrets
import sys
import threading
import time
from contextlib import closing
from datetime import datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import workflow

ACCOUNTS = {"applicant": "Соискатель", "applicant2": "Второй соискатель", "holder": "Держатель фонда"}
ACCOUNTS.update({f"expert{i}": f"Эксперт {i} · {workflow.AREAS[(i - 1) // 4]}" for i in range(1, 13)})
PASSWORDS = {}
SESSIONS = {}


def esc(value):
    return html.escape(str(value), quote=True)


def timestamp(value):
    return datetime.fromtimestamp(value).strftime("%d.%m.%Y %H:%M:%S")


def form(action, fields, app_id=None):
    identifier = "" if app_id is None else f'<input type="hidden" name="application" value="{esc(app_id)}">'
    return f'<form method="post" action="/{action}">{identifier}{fields}</form>'


def application_form(action, app=None):
    title = esc(app["title"]) if app else ""
    description = esc(app["description"]) if app else ""
    options = "".join(
        f'<option{" selected" if app and app["area"] == area else ""}>{esc(area)}</option>'
        for area in workflow.AREAS
    )
    return form(action, f'<label>Название<input name="title" value="{title}" required></label>'
                f'<label>Описание<textarea name="description" required>{description}</textarea></label>'
                f'<label>Область<select name="area">{options}</select></label><button>Сохранить</button>',
                app["id"] if app else None)


def card(db, user, app, now, cutoff):
    app_id, status = app["id"], app["status"]
    fields = [f'<article><h3>{esc(app["title"])}</h3>',
              f'<p><strong>{workflow.STATUS[status]}</strong> · {esc(app["area"])}</p>',
              f'<p>{esc(app["description"])}</p>']
    if app["final_score"] is not None:
        fields.append(f'<p>Средняя оценка · {app["final_score"]:.2f} из 10</p>')
    if app["applicant"] == user and status == "SUBMITTED" and (cutoff is None or now < cutoff):
        fields.append("<details><summary>Редактировать заявку</summary>" + application_form("edit", app) + "</details>")
    if user.startswith("expert"):
        assignment = db.execute("SELECT due FROM assignments WHERE application = ? AND expert = ?",
                                (app_id, user)).fetchone()
        fields.append(f'<p>Срок оценки · {timestamp(assignment["due"])}</p>')
        fields.append(form("score", '<label>Оценка<input type="number" name="value" min="0" max="10" required></label>'
                           '<label>Комментарий<textarea name="comment"></textarea></label>'
                           '<button>Отправить оценку</button>', app_id))
    if user == "holder":
        assignments = db.execute("SELECT expert, assignments.status, value, comment FROM assignments "
                                 "LEFT JOIN scores ON assignment = assignments.id "
                                 "WHERE application = ? ORDER BY due, expert", (app_id,))
        for assignment in assignments:
            if assignment["value"] is None:
                result = "Срок истёк" if assignment["status"] == "EXPIRED" else "Ожидается оценка"
            else:
                result = f'{assignment["value"]} из 10 · {esc(assignment["comment"])}'
            fields.append(f'<p>{esc(ACCOUNTS[assignment["expert"]])} · {result}</p>')
        if status == "DISTRIBUTED" and db.execute(
            "SELECT count(*) FROM assignments WHERE application = ? AND status <> 'EXPIRED'", (app_id,)
        ).fetchone()[0] < 3:
            fields.append("<p>Недостаточно доступных экспертов для замены.</p>")
        if status == "IN_TOP_N":
            fields.append(form("decide", '<button name="decision" value="APPROVED">Одобрить</button> '
                               '<button name="decision" value="REJECTED">Отклонить</button>', app_id))
    if user == app["applicant"] and status == "APPROVED":
        fields.append(form("report", '<label>Содержимое отчёта<textarea name="content" required></textarea></label>'
                           '<button>Прикрепить отчёт</button>', app_id))
    if status in {"REPORT_SUBMITTED", "REPORT_READ"}:
        report = db.execute("SELECT * FROM reports WHERE application = ?", (app_id,)).fetchone()
        fields.append(f'<h4>Отчёт от {timestamp(report["submitted_at"])}</h4><p>{esc(report["content"])}</p>')
        if user == "holder" and status == "REPORT_SUBMITTED":
            fields.append(form("read", "<button>Отчёт прочитан</button>", app_id))
    return "".join(fields) + "</article>"


def dashboard(db, user, now, archive):
    cutoff = workflow.deadline(db)
    parts = [f'<p>{esc(ACCOUNTS[user])}</p>', form("logout", "<button>Выйти</button>")]
    if cutoff is not None:
        parts.append(f'<p>Срок подачи заявок · {timestamp(cutoff)}</p>')
    if user == "holder":
        if cutoff is None:
            parts.append(form("deadline", '<label>Закрыть приём через столько минут'
                              '<input name="minutes" type="number" min="0" max="525600" value="5" required></label>'
                              '<button>Установить срок</button>'))
        elif now >= cutoff:
            parts.append(form("rank", "<button>Сформировать рейтинг</button>"))
        parts.append('<p><a href="/">Рабочий список</a> · <a href="/?archive=1">Архив</a></p>')
        condition = "status = 'REPORT_READ'" if archive else "status <> 'REPORT_READ'"
        apps = db.execute(f"SELECT * FROM applications WHERE {condition} "
                          "ORDER BY area, final_score DESC, submitted_at")
    elif user.startswith("expert"):
        apps = db.execute("""
            SELECT a.* FROM applications a JOIN assignments x ON x.application = a.id
            WHERE x.expert = ? AND x.status = 'ASSIGNED' AND x.due > ? AND a.status = 'DISTRIBUTED'
            ORDER BY x.due
        """, (user, now))
    else:
        if cutoff is None or now < cutoff:
            parts.append("<h2>Новая заявка</h2>" + application_form("submit"))
        apps = db.execute("SELECT * FROM applications WHERE applicant = ? ORDER BY submitted_at DESC", (user,))
    parts.append("<h2>Архив</h2>" if archive and user == "holder" else "<h2>Заявки</h2>")
    parts.append("".join(card(db, user, app, now, cutoff) for app in apps) or "<p>Список пуст.</p>")
    return "".join(parts)


def page(content, error=""):
    alert = f'<p role="alert">{esc(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ДайДенег</title>
<style>
body {{font: 1rem/1.5 system-ui; background: #f1f5f9; color: #18263b; max-width: 52rem; margin: 2rem auto; padding: 0 1rem}}
article {{background: white; border: 1px solid #ccd7e3; border-radius: .7rem; padding: 1rem; margin: 1rem 0}}
article p {{white-space: pre-wrap; overflow-wrap: anywhere}}
label {{display: block; margin: .5rem 0}}
input, textarea, select {{display: block; font: inherit; padding: .35rem; box-sizing: border-box; width: min(100%, 36rem)}}
textarea {{min-height: 5rem}} form {{margin: .6rem 0}}
button {{background: #17486e; color: white; border: 0; border-radius: .3rem; padding: .55rem .85rem; font: inherit; cursor: pointer}}
a {{color: #17486e}} [role=alert] {{color: #a02323}}
</style>
<h1>ДайДенег</h1>{alert}{content}</html>"""


class Handler(BaseHTTPRequestHandler):
    def redirect(self, cookie=None):
        self.send_response(303)
        self.send_header("Location", "/")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def dispatch(self, post=False):
        url = urlsplit(self.path)
        if not post and url.path != "/":
            self.send_error(404)
            return
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("session")
        except CookieError:
            cookie = None
        token = cookie.value if cookie else ""
        user = SESSIONS.get(token)
        error = ""
        now = time.time()
        if post:
            action = url.path.lstrip("/")
            try:
                size = int(self.headers.get("Content-Length", "0"))
                workflow.require(0 <= size <= 256_000, "Недопустимый размер формы.")
                fields = parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True)
                if action == "login":
                    login = fields.get("login", [""])[0]
                    password = fields.get("password", [""])[0]
                    workflow.require(login in PASSWORDS and secrets.compare_digest(
                        password.encode(), PASSWORDS.get(login, "").encode()), "Проверьте логин и пароль.")
                    SESSIONS.pop(token, None)
                    token = secrets.token_urlsafe(32)
                    SESSIONS[token] = login
                    self.redirect(f"session={token}; Path=/; HttpOnly; SameSite=Strict")
                    return
                workflow.require(user, "Войдите в систему.")
                if action == "logout":
                    SESSIONS.pop(token, None)
                    self.redirect("session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict")
                    return
                with closing(workflow.connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    workflow.change(db, user, action, fields, now)
                self.redirect()
                return
            except ValueError as exc:
                error = str(exc) if not str(exc).startswith("invalid literal") else "Проверьте числовые поля."
        if user:
            with closing(workflow.connect()) as db, db:
                db.execute("BEGIN")
                content = dashboard(db, user, now, "archive" in parse_qs(url.query))
        else:
            content = form("login", '<label>Логин<input name="login" autocomplete="username" required></label>'
                           '<label>Пароль<input name="password" type="password" autocomplete="current-password" required></label>'
                           '<button>Войти</button>')
        response = page(content, error).encode("utf-8")
        self.send_response(400 if error else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    do_GET = dispatch

    def do_POST(self):
        self.dispatch(post=True)


def scheduler(stop):
    while not stop.is_set():
        try:
            with closing(workflow.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                workflow.schedule(db, time.time())
        except Exception as exc:
            print(f"Ошибка планировщика: {exc}", file=sys.stderr, flush=True)
        stop.wait(2)


def main(port=8000):
    workflow.initialize()
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        for login, label in ACCOUNTS.items():
            PASSWORDS[login] = secrets.token_urlsafe(8)
            print(f"{label:<30} {login:<12} {PASSWORDS[login]}")
        print(f"Откройте http://127.0.0.1:{port}", flush=True)
        stop = threading.Event()
        worker = threading.Thread(target=scheduler, args=(stop,), daemon=True)
        worker.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            worker.join()


if __name__ == "__main__":
    main()
