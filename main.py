"""Console grant system. SQLite by default; PostgreSQL via GRANT_DSN."""
import os
import sqlite3
import random
import sys
from dataclasses import dataclass
from enum import Enum
from uuid import uuid4
from datetime import datetime, timezone
from contextlib import contextmanager

class UserRole(str, Enum):
    APPLICANT = 'APPLICANT'
    EXPERT = 'EXPERT'
    HOLDER = 'HOLDER'

class ApplicationStatus(str, Enum):
    SUBMITTED = 'SUBMITTED'
    DISTRIBUTED = 'DISTRIBUTED'
    SCORED = 'SCORED'
    PASSED_THRESHOLD = 'PASSED_THRESHOLD'
    IN_TOP_N = 'IN_TOP_N'
    APPROVED = 'APPROVED'
    REJECTED = 'REJECTED'
    REPORT_SUBMITTED = 'REPORT_SUBMITTED'

class AssignmentStatus(str, Enum):
    ASSIGNED = 'ASSIGNED'
    SCORED = 'SCORED'
    EXPIRED = 'EXPIRED'
    CANCELLED = 'CANCELLED'

class ReportStatus(str, Enum):
    SUBMITTED = 'SUBMITTED'
    READ = 'READ'

def uid():
    return str(uuid4())

def now():
    return datetime.now(timezone.utc).isoformat()

@dataclass
class User:
    id: str
    fio: str
    email: str
    phone: str
    role: str

@dataclass
class ExpertProfile:
    user_id: str
    area_of_expertise: str
    is_available: int = 1

@dataclass
class Application:
    id: str
    applicant_id: str
    description: str
    area: str
    final_score: float | None
    status: str
    submitted_at: str

@dataclass
class Assignment:
    id: str
    application_id: str
    expert_id: str
    assigned_at: str
    status: str

@dataclass
class Score:
    id: str
    assignment_id: str
    value: int
    comment: str
    scored_at: str

@dataclass
class Report:
    id: str
    application_id: str
    content: str
    status: str
    submitted_at: str
    read_at: str | None = None
SCHEMA = '\nCREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,fio TEXT NOT NULL,email TEXT NOT NULL UNIQUE,phone TEXT NOT NULL,role TEXT NOT NULL);\nCREATE TABLE IF NOT EXISTS experts(user_id TEXT PRIMARY KEY REFERENCES users(id),area_of_expertise TEXT NOT NULL,is_available INTEGER NOT NULL);\nCREATE TABLE IF NOT EXISTS applications(id TEXT PRIMARY KEY,applicant_id TEXT NOT NULL REFERENCES users(id),description TEXT NOT NULL,area TEXT NOT NULL,final_score REAL,status TEXT NOT NULL,submitted_at TEXT NOT NULL);\nCREATE TABLE IF NOT EXISTS assignments(id TEXT PRIMARY KEY,application_id TEXT NOT NULL REFERENCES applications(id),expert_id TEXT NOT NULL REFERENCES experts(user_id),assigned_at TEXT NOT NULL,status TEXT NOT NULL,UNIQUE(application_id,expert_id));\nCREATE TABLE IF NOT EXISTS scores(id TEXT PRIMARY KEY,assignment_id TEXT NOT NULL UNIQUE REFERENCES assignments(id),value INTEGER NOT NULL CHECK(value BETWEEN 0 AND 10),comment TEXT NOT NULL,scored_at TEXT NOT NULL);\nCREATE TABLE IF NOT EXISTS reports(id TEXT PRIMARY KEY,application_id TEXT NOT NULL UNIQUE REFERENCES applications(id),content TEXT NOT NULL,status TEXT NOT NULL,submitted_at TEXT NOT NULL,read_at TEXT);\n'

class Database:

    def __init__(self, path='grants.db', dsn=None):
        self._pg = bool(dsn)
        if self._pg:
            import psycopg
            self._conn = psycopg.connect(dsn, autocommit=True)
        else:
            self._conn = sqlite3.connect(path, isolation_level=None)
            self._conn.execute('PRAGMA foreign_keys=ON')
        for sql in SCHEMA.split(';'):
            if sql.strip():
                self.execute(sql)

    def execute(self, sql, args=()):
        return self._conn.execute(sql.replace('?', '%s') if self._pg else sql, args)

    @contextmanager
    def transaction(self):
        self.execute('BEGIN' if self._pg else 'BEGIN IMMEDIATE')
        try:
            if self._pg:
                self.execute('SELECT pg_advisory_xact_lock(76192834)')
            yield
            self.execute('COMMIT')
        except BaseException:
            self.execute('ROLLBACK')
            raise

    def close(self):
        self._conn.close()

class Repository:

    def __init__(self, db):
        self._db = db

    def rows(self, sql, args=()):
        return self._db.execute(sql, args).fetchall()

    def objects(self, cls, sql, args=()):
        return [cls(*r) for r in self.rows(sql, args)]

    def one(self, cls, sql, args=()):
        rows = self.objects(cls, sql, args)
        if not rows:
            raise ValueError('Запись не найдена')
        return rows[0]

    def insert(self, table, obj):
        values = tuple(vars(obj).values())
        cols = ','.join(vars(obj))
        marks = ','.join(('?' for _ in values))
        self._db.execute(f'INSERT INTO {table} ({cols}) VALUES ({marks})', values)

class UserRepository(Repository):

    def findById(self, id):
        return self.one(User, 'SELECT * FROM users WHERE id=?', (id,))

    def findAllByRole(self, role):
        return self.objects(User, 'SELECT * FROM users WHERE role=?', (role,))

    def hasApplicantsWithoutApplications(self):
        return bool(self.rows('''
            SELECT 1 FROM users AS u WHERE u.role = 'APPLICANT'
            AND NOT EXISTS (SELECT 1 FROM applications AS a WHERE a.applicant_id = u.id)
            LIMIT 1
        '''))

    def save(self, u):
        self.insert('users', u)

class ExpertRepository(Repository):

    def findAvailableByArea(self, area):
        return self.objects(ExpertProfile, 'SELECT * FROM experts WHERE area_of_expertise=? AND is_available=1', (area,))

    def findAll(self):
        return self.objects(ExpertProfile, 'SELECT * FROM experts ORDER BY area_of_expertise,user_id')

    def save(self, e):
        self.insert('experts', e)

class ApplicationRepository(Repository):

    def save(self, a):
        self.insert('applications', a)

    def findById(self, id):
        return self.one(Application, 'SELECT * FROM applications WHERE id=?', (id,))

    def findAll(self):
        return self.objects(Application, 'SELECT * FROM applications ORDER BY submitted_at,id')

    def findByStatus(self, s):
        return self.objects(Application, 'SELECT * FROM applications WHERE status=? ORDER BY submitted_at,id', (s,))

    def findByApplicant(self, id):
        return self.objects(Application, 'SELECT * FROM applications WHERE applicant_id=?', (id,))

    def update(self, a):
        self._db.execute('UPDATE applications SET final_score=?,status=? WHERE id=?', (a.final_score, a.status, a.id))

class AssignmentRepository(Repository):

    def saveAll(self, items):
        for a in items:
            self.insert('assignments', a)

    def findByExpert(self, id):
        return self.objects(Assignment, 'SELECT * FROM assignments WHERE expert_id=?', (id,))

    def findByApplication(self, id):
        return self.objects(Assignment, 'SELECT * FROM assignments WHERE application_id=?', (id,))

    def countActiveByExpertIds(self, ids):
        counts = dict(self.rows("SELECT expert_id,COUNT(*) FROM assignments WHERE status='ASSIGNED' GROUP BY expert_id"))
        return {i: counts.get(i, 0) for i in ids}

    def update(self, a):
        self._db.execute('UPDATE assignments SET status=? WHERE id=?', (a.status, a.id))

class ScoreRepository(Repository):

    def save(self, s):
        self.insert('scores', s)

    def update(self, s):
        self._db.execute('UPDATE scores SET value=?,comment=?,scored_at=? WHERE id=?', (s.value, s.comment, s.scored_at, s.id))

    def findByApplication(self, id):
        return self.objects(Score, "SELECT s.* FROM scores s JOIN assignments a ON a.id=s.assignment_id WHERE a.application_id=? AND a.status='SCORED'", (id,))

class ReportRepository(Repository):

    def save(self, r):
        self.insert('reports', r)

    def findByApplication(self, id):
        return self.one(Report, 'SELECT * FROM reports WHERE application_id=?', (id,))

    def update(self, r):
        self._db.execute('UPDATE reports SET status=?,read_at=? WHERE id=?', (r.status, r.read_at, r.id))

def require(condition, message):
    if not condition:
        raise ValueError(message)

class ApplicationService:

    def __init__(self, apps):
        self._apps = apps

    def submitApplication(self, user, desc, area):
        require(user.role == 'APPLICANT', 'Недостаточно прав')
        require(not self._apps.findByApplicant(user.id), 'Вы уже подали заявку. Разрешена только одна заявка')
        require(desc.strip() and area.strip(), 'Заполните описание и направление')
        a = Application(uid(), user.id, desc.strip(), area.strip().casefold(), None, 'SUBMITTED', now())
        self._apps.save(a)
        return a

class Distribution:

    def __init__(self, apps, experts, assignments):
        self._apps = apps
        self._experts = experts
        self._assignments = assignments

    def distribute(self, apps):
        result = {}
        for a in apps:
            existing = self._assignments.findByApplication(a.id)
            valid = [x for x in existing if x.status in ('ASSIGNED', 'SCORED')]
            need = 3 - len(valid)
            candidates = [e for e in self._experts.findAvailableByArea(a.area) if e.user_id not in {x.expert_id for x in existing}]
            if len(candidates) < need:
                result[a.id] = 'Недостаточно экспертов'
                continue
            loads = self._assignments.countActiveByExpertIds([e.user_id for e in candidates])
            random.shuffle(candidates)
            candidates.sort(key=lambda e: loads[e.user_id])
            self._assignments.saveAll([Assignment(uid(), a.id, e.user_id, now(), 'ASSIGNED') for e in candidates[:need]])
            a.status = 'DISTRIBUTED'
            self._apps.update(a)
            result[a.id] = 'Распределена'
        return result

class ScoreEvaluator:

    def __init__(self, apps, scores, assignments):
        self._apps = apps
        self._scores = scores
        self._assignments = assignments

    def submitScore(self, user, id, value, comment):
        a = self._apps.findById(id)
        require(a.status == 'DISTRIBUTED', 'Оценивание закрыто')
        require(type(value) is int and 0 <= value <= 10, 'Оценка от 0 до 10')
        matches = [x for x in self._assignments.findByApplication(id) if x.expert_id == user.id and x.status in ('ASSIGNED', 'SCORED')]
        require(len(matches) == 1, 'Нет активного назначения')
        x = matches[0]
        if x.status == 'SCORED':
            score = next((s for s in self._scores.findByApplication(id) if s.assignment_id == x.id))
            score.value = value
            score.comment = comment
            score.scored_at = now()
            self._scores.update(score)
        else:
            self._scores.save(Score(uid(), x.id, value, comment, now()))
            x.status = 'SCORED'
            self._assignments.update(x)
        scores = self._scores.findByApplication(id)
        if len(scores) == 3:
            a.final_score = sum((s.value for s in scores)) / 3
            a.status = 'SCORED'
            self._apps.update(a)

    def evaluateApplication(self, a, threshold=6, min_count=2):
        scores = self._scores.findByApplication(a.id)
        require(len(scores) == 3, 'Нужны три оценки')
        a.status = 'PASSED_THRESHOLD' if sum((s.value >= threshold for s in scores)) >= min_count else 'REJECTED'
        self._apps.update(a)

class TopSelector:

    def __init__(self, apps):
        self._apps = apps

    def selectTopNByArea(self, apps, n=3):
        groups = {}
        for a in apps:
            groups.setdefault(a.area, []).append(a)
        result = {}
        for area, items in groups.items():
            items.sort(key=lambda a: (-a.final_score, a.submitted_at, a.id))
            result[area] = items[:n]
            for i, a in enumerate(items):
                a.status = 'IN_TOP_N' if i < n else 'REJECTED'
                self._apps.update(a)
        return result

class DecisionService:

    def __init__(self, apps, scores):
        self._apps = apps
        self._scores = scores

    def decide(self, id, approved):
        a = self._apps.findById(id)
        scores = self._scores.findByApplication(id)
        require(a.status == 'IN_TOP_N' and len(scores) == 3 and (a.final_score is not None) and (sum((s.value >= 6 for s in scores)) >= 2), 'Решение возможно только после трёх оценок, прохождения порога и попадания в топ-N')
        a.status = 'APPROVED' if approved else 'REJECTED'
        self._apps.update(a)

class ReportService:

    def __init__(self, apps, reports):
        self._apps = apps
        self._reports = reports

    def submitReport(self, user, id, content):
        a = self._apps.findById(id)
        require(a.applicant_id == user.id and a.status == 'APPROVED', 'Отчёт недоступен')
        require(content.strip(), 'Пустой отчёт')
        self._reports.save(Report(uid(), id, content, 'SUBMITTED', now()))
        a.status = 'REPORT_SUBMITTED'
        self._apps.update(a)

    def markAsRead(self, id):
        r = self._reports.findByApplication(id)
        r.status = 'READ'
        r.read_at = now()
        self._reports.update(r)

class GrantSystem:
    """Facade: all console operations pass through this public interface."""

    def __init__(self, db):
        self._db = db
        self._users = UserRepository(db)
        self._experts = ExpertRepository(db)
        self._apps = ApplicationRepository(db)
        self._assignments = AssignmentRepository(db)
        self._scores = ScoreRepository(db)
        self._reports = ReportRepository(db)
        self._applicationService = ApplicationService(self._apps)
        self._distribution = Distribution(self._apps, self._experts, self._assignments)
        self._scoreEvaluator = ScoreEvaluator(self._apps, self._scores, self._assignments)
        self._topSelector = TopSelector(self._apps)
        self._decisionService = DecisionService(self._apps, self._scores)
        self._reportService = ReportService(self._apps, self._reports)

    def actor(self, id, role=None):
        u = self._users.findById(id)
        require(role is None or u.role == role, 'Недостаточно прав')
        return u

    def submitApplication(self, id, desc, area):
        with self._db.transaction():
            a = self._applicationService.submitApplication(self.actor(id, 'APPLICANT'), desc, area)
            self._runDistribution([a])
            return self._apps.findById(a.id)

    def listApplications(self, id):
        u = self.actor(id)
        if u.role == 'APPLICANT':
            return self._apps.findByApplicant(id)
        if u.role == 'EXPERT':
            return [self._apps.findById(x.application_id) for x in self._assignments.findByExpert(id) if x.status in ('ASSIGNED', 'SCORED')]
        return self._apps.findAll()

    def getApplication(self, id, app):
        matches = [a for a in self.listApplications(id) if a.id == app]
        require(matches, 'Нет доступа к заявке')
        return matches[0]

    def _runDistribution(self, apps):
        return self._distribution.distribute(apps)

    def _retryDistribution(self):
        with self._db.transaction():
            return self._runDistribution(self._apps.findByStatus('SUBMITTED') + self._apps.findByStatus('DISTRIBUTED'))

    def pendingExperts(self, holder_id, app_id):
        self.actor(holder_id, 'HOLDER')
        self.getApplication(holder_id, app_id)
        return [self._users.findById(x.expert_id) for x in self._assignments.findByApplication(app_id) if x.status == 'ASSIGNED']

    def expireAssignment(self, id, app, expert):
        with self._db.transaction():
            self.actor(id, 'HOLDER')
            a = self._apps.findById(app)
            require(a.status == 'DISTRIBUTED', 'Замена недоступна')
            matches = [x for x in self._assignments.findByApplication(app) if x.expert_id == expert and x.status == 'ASSIGNED']
            require(len(matches) == 1, 'Нет активного назначения')
            x = matches[0]
            x.status = 'EXPIRED'
            self._assignments.update(x)
            return self._runDistribution([a])

    def submitScore(self, id, app, value, comment=''):
        with self._db.transaction():
            self._scoreEvaluator.submitScore(self.actor(id, 'EXPERT'), app, value, comment)
            self._finalizeIfReady()

    def _finalizeIfReady(self):
        if self._users.hasApplicantsWithoutApplications():
            return
        if self._apps.findByStatus('SUBMITTED') or self._apps.findByStatus('DISTRIBUTED'):
            return
        for a in self._apps.findByStatus('SCORED'):
            self._scoreEvaluator.evaluateApplication(a)
        self._formFinalRating()

    def _formFinalRating(self):
        return self._topSelector.selectTopNByArea(self._apps.findByStatus('PASSED_THRESHOLD'), 3)

    def ownScore(self, id, app):
        self.actor(id, 'EXPERT')
        self.getApplication(id, app)
        ids = {x.id for x in self._assignments.findByApplication(app) if x.expert_id == id}
        return next((s for s in self._scores.findByApplication(app) if s.assignment_id in ids), None)

    def approveApplication(self, id, app, approved=True):
        with self._db.transaction():
            self.actor(id, 'HOLDER')
            self._decisionService.decide(app, approved)

    def submitReport(self, id, app, content):
        with self._db.transaction():
            self._reportService.submitReport(self.actor(id, 'APPLICANT'), app, content)

    def readReport(self, id, app):
        with self._db.transaction():
            self.actor(id, 'HOLDER')
            self._reportService.markAsRead(app)
            return self._reports.findByApplication(app)

    def expertDirectory(self):
        profiles = self._experts.findAll()
        loads = self._assignments.countActiveByExpertIds([e.user_id for e in profiles])
        return {e.user_id: (e.area_of_expertise, loads[e.user_id], bool(e.is_available)) for e in profiles}

    def availableAreas(self):
        return sorted({e.area_of_expertise for e in self._experts.findAll()})

    def createApplicants(self, names):
        names = [name.strip() for name in names if name.strip()]
        require(names, 'Введите имя хотя бы одного заявителя')
        with self._db.transaction():
            self._seedDemoUsers()
            for name in names:
                self._createDemoUser(name, 'APPLICANT')

    def demoUsers(self):
        with self._db.transaction():
            self._seedDemoUsers()
        return self._users.objects(User, 'SELECT * FROM users ORDER BY fio')

    def _seedDemoUsers(self):
        if self._users.rows('SELECT 1 FROM users LIMIT 1'):
            return
        self._createDemoUser('Анна', 'APPLICANT')
        self._createDemoUser('Держатель', 'HOLDER')
        for number, area in enumerate(['it'] * 4 + ['economics'] * 3, 1):
            expert = self._createDemoUser(f'Эксперт {number}', 'EXPERT')
            self._experts.save(ExpertProfile(expert.id, area))

    def _createDemoUser(self, name, role):
        user_id = uid()
        user = User(user_id, name, user_id + '@demo.local', '', role)
        self._users.save(user)
        return user

class Scheduler:
    """Optional internal retry trigger; immediate distribution needs no timer."""

    def __init__(self, system, deadline):
        self._system = system
        self._deadline = deadline

    def runIfDeadlineReached(self):
        if datetime.now(timezone.utc) >= self._deadline:
            return self._system._retryDistribution()

def choose(items, label):
    require(items, 'Список пуст')
    for i, x in enumerate(items, 1):
        print(i, label(x))
    i = int(input('Номер: '))
    require(1 <= i <= len(items), 'Неверный номер')
    return items[i - 1]

def console(system):
    users = system.demoUsers()
    while True:
        try:
            print('\n0 — выход; выберите пользователя (демо-вход)')
            directory = system.expertDirectory()

            def user_label(u):
                if u.id not in directory:
                    return f'{u.fio} [{u.role}]'
                area, load, available = directory[u.id]
                return f"{u.fio} [EXPERT | {area} | активных заявок: {load} | {('доступен' if available else 'недоступен')}]"
            for i, u in enumerate(users, 1):
                print(i, user_label(u))
            i = int(input('> '))
            if i == 0:
                return
            require(1 <= i <= len(users), 'Неверный номер')
            u = users[i - 1]
            while True:
                print('\n', u.fio, '| 1 — заявки | 0 — сменить пользователя')
                items = system.listApplications(u.id)
                actions = {'1': 'заявки'}
                if u.role == 'APPLICANT':
                    if not items:
                        actions['2'] = 'подать'
                    elif items and items[0].status == 'APPROVED':
                        actions['2'] = 'отчёт'
                elif u.role == 'EXPERT':
                    if any((a.status == 'DISTRIBUTED' for a in items)):
                        actions['2'] = 'выставить / изменить оценку'
                else:
                    actions.update({'2': 'решение', '3': 'прочитать отчёт', '4': 'заменить эксперта'})
                print(' | '.join((f'{k} — {v}' for k, v in actions.items() if k != '1')))

                def label(a):
                    status = {'IN_TOP_N': 'Прошёл в топ', 'REJECTED': 'Не прошёл / отклонён', 'SCORED': 'Оценён, ожидание рейтинга', 'APPROVED': 'Прошёл в топ, одобрен'}.get(a.status, a.status)
                    own = system.ownScore(u.id, a.id) if u.role == 'EXPERT' else None
                    return f'{a.description} | {a.area} | {status} | итог: {a.final_score}' + (f" | ваша оценка: {(own.value if own else 'не выставлена')}" if u.role == 'EXPERT' else '')
                try:
                    op = input('> ')
                    if op == '0':
                        break
                    require(op in actions, 'Действие недоступно')
                    if op == '1':
                        items = system.listApplications(u.id)
                        if not items:
                            print('Нет заявок')
                        for a in items:
                            print(label(a))
                        continue

                    def app(statuses=None):
                        return choose([a for a in system.listApplications(u.id) if statuses is None or a.status in statuses], label).id

                    def area():
                        return choose(system.availableAreas(), str)
                    if u.role == 'APPLICANT':
                        if op == '2' and (not items):
                            require(not system.listApplications(u.id), 'Вы уже подали заявку. Разрешена только одна заявка')
                            a = system.submitApplication(u.id, input('Описание: '), area())
                            print(f'Заявка {a.id}: {a.status}')
                            print('Назначены три эксперта' if a.status == 'DISTRIBUTED' else 'Ожидает распределения: недостаточно подходящих экспертов')
                        elif op == '2':
                            system.submitReport(u.id, app({'APPROVED'}), input('Отчёт: '))
                        else:
                            raise ValueError('Неизвестная команда')
                    elif u.role == 'EXPERT' and op == '2':
                        system.submitScore(u.id, app({'DISTRIBUTED'}), int(input('Балл 0–10: ')), input('Комментарий: '))
                    elif u.role == 'HOLDER':
                        if op == '2':
                            a = app({'IN_TOP_N'})
                            answer = input('Одобрить? (да/нет): ').strip().lower()
                            require(answer in ('да', 'нет'), 'Введите да или нет')
                            system.approveApplication(u.id, a, answer == 'да')
                        elif op == '3':
                            print(system.readReport(u.id, app({'REPORT_SUBMITTED'})))
                        elif op == '4':
                            a = app()
                            e = choose([x for x in users if x.role == 'EXPERT'], user_label)
                            print(system.expireAssignment(u.id, a, e.id))
                        else:
                            raise ValueError('Неизвестная команда')
                    else:
                        raise ValueError('Неизвестная команда')
                    print('Операция выполнена')
                except ValueError as e:
                    print('Ошибка:', e)
        except ValueError as e:
            print('Ошибка:', e)
if __name__ == '__main__':
    from webapp import run
    run()