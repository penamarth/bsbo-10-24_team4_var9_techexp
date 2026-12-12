"""Local web interface. All domain operations go through GrantSystem."""
import os
from contextlib import contextmanager
from html import escape
from urllib.parse import parse_qs
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from main import Database, GrantSystem

app = FastAPI()
STATUS = dict(SUBMITTED='Ожидает распределения', DISTRIBUTED='На оценивании', SCORED='Оценена', PASSED_THRESHOLD='Прошла порог', IN_TOP_N='Прошла в топ', REJECTED='Не прошла / отклонена', APPROVED='Одобрена', REPORT_SUBMITTED='Отчёт подан')
ROLES = dict(APPLICANT='Заявитель', EXPERT='Эксперт', HOLDER='Держатель фонда')

@contextmanager
def system():
    db = Database(path=os.getenv('GRANT_DB', 'grants.db'), dsn=os.getenv('GRANT_DSN'))
    try:
        yield GrantSystem(db)
    finally:
        db.close()


def e(value):
    return escape(str(value), quote=True)


def page(body, status=200):
    return HTMLResponse('''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Грантовый конкурс</title><style>
    *{box-sizing:border-box}body{font:16px system-ui,sans-serif;background:#f1f5f9;color:#17233b;margin:0}main{max-width:1000px;margin:40px auto;padding:24px}header{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}h1{font-size:30px}article,section{background:white;border:1px solid #dbe3ee;border-radius:12px;padding:22px;margin:16px 0}label{display:block;margin:10px 0}input,textarea,select{font:inherit;padding:10px;border:1px solid #b7c5d6;border-radius:6px;max-width:100%}textarea{width:100%;min-height:90px}button{background:#2458a6;color:white;border:0;border-radius:6px;padding:10px 16px;font:inherit;cursor:pointer;margin:4px 4px 4px 0}a{color:#2458a6}small{color:#52647c}.badge{background:#e5eefb;padding:5px 10px;border-radius:8px}p{overflow-wrap:anywhere;white-space:pre-wrap}form{margin:8px 0}.error{color:#a32222}</style><main>'''+body+'</main></html>', status_code=status)


def form(action, user, fields='', item='', label='Выполнить'):
    return f'<form method="post" action="/action"><input type="hidden" name="action" value="{e(action)}"><input type="hidden" name="user" value="{e(user)}"><input type="hidden" name="item" value="{e(item)}">{fields}<button>{e(label)}</button></form>'


@app.get('/', response_class=HTMLResponse)
def home():
    with system() as s:
        users = s.demoUsers()
        directory = s.expertDirectory()
        body = '<h1>Грантовый конкурс</h1><p>Выберите пользователя для демонстрационного входа.</p><section>'
        for u in users:
            info = ''
            if u.id in directory:
                area, load, available = directory[u.id]
                info = f' · {area} · активных заявок: {load} · '+('доступен' if available else 'недоступен')
            body += f'<p><a href="/dashboard/{e(u.id)}">{e(u.fio)} — {e(ROLES[u.role])}</a>{e(info)}</p>'
        return page(body+'</section>')


@app.get('/dashboard/{user}', response_class=HTMLResponse)
def dashboard(user: str):
    with system() as s:
        try:
            u = s.actor(user)
            items = s.listApplications(user)
            body = f'<header><h1>{e(u.fio)} — {e(ROLES[u.role])}</h1><a href="/">Сменить пользователя</a></header><a href="">Обновить</a><h2>Заявки</h2>'
            if not items:
                body += '<p>Заявок пока нет.</p>'
                if u.role == 'APPLICANT':
                    options = ''.join(f'<option>{e(a)}</option>' for a in s.availableAreas())
                    body += '<section>'+form('submit',user,f'<label>Описание<textarea name="description" required></textarea></label><label>Направление <select name="area">{options}</select></label>',label='Подать заявку')+'</section>'
            for a in items:
                body += f'<article><span class="badge">{e(STATUS.get(a.status,a.status))}</span><p>{e(a.description)}</p><p>Направление: {e(a.area)} · Итоговый балл: {e(a.final_score if a.final_score is not None else "—")}</p>'
                if u.role == 'EXPERT':
                    own = s.ownScore(user,a.id)
                    body += f'<p>Ваша оценка: {e(own.value if own else "не выставлена")}</p>'
                    if a.status == 'DISTRIBUTED':
                        body += form('score',user,f'<label>Балл <input type="number" name="value" min="0" max="10" required value="{own.value if own else 6}"></label><label>Комментарий<textarea name="comment">{e(own.comment if own else "")}</textarea></label>',a.id,'Изменить оценку' if own else 'Выставить оценку')
                if u.role == 'APPLICANT' and a.status == 'APPROVED':
                    body += form('report',user,'<label>Текст отчёта<textarea name="content" required></textarea></label>',a.id,'Подать отчёт')
                if u.role == 'HOLDER':
                    if a.status == 'IN_TOP_N':
                        body += form('approve',user,item=a.id,label='Одобрить')+form('reject',user,item=a.id,label='Отклонить')
                    if a.status == 'REPORT_SUBMITTED':
                        body += form('read',user,item=a.id,label='Прочитать отчёт')
                    if a.status == 'DISTRIBUTED':
                        pending = s.pendingExperts(user,a.id)
                        if pending:
                            options = ''.join(f'<option value="{e(x.id)}">{e(x.fio)}</option>' for x in pending)
                            body += form('replace',user,f'<select name="expert">{options}</select>',a.id,'Заменить эксперта')
                body += '</article>'
            return page(body)
        except ValueError as exc:
            return page(f'<p class="error">{e(exc)}</p><a href="/">Назад</a>',400)


@app.post('/action')
async def action(request: Request):
    data = parse_qs((await request.body()).decode(), keep_blank_values=True)
    def get(key):
        return data.get(key,[''])[0]
    user, item, op = get('user'), get('item'), get('action')
    back = f'/dashboard/{user}'
    with system() as s:
        try:
            if op == 'submit': s.submitApplication(user,get('description'),get('area'))
            elif op == 'score': s.submitScore(user,item,int(get('value')),get('comment'))
            elif op in ('approve','reject'): s.approveApplication(user,item,op == 'approve')
            elif op == 'report': s.submitReport(user,item,get('content'))
            elif op == 'replace': s.expireAssignment(user,item,get('expert'))
            elif op == 'read':
                report = s.readReport(user,item)
                return page(f'<h1>Отчёт</h1><article><p>{e(report.content)}</p></article><a href="{e(back)}">Назад</a>')
            else: raise ValueError('Неизвестное действие')
            return RedirectResponse(back,status_code=303)
        except ValueError as exc:
            return page(f'<h1>Ошибка</h1><p class="error">{e(exc)}</p><a href="{e(back)}">Назад</a>',400)


def run():
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=8000)
