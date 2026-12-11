"""Запуск веб-приложения с готовыми примерами для показа."""

import argparse
import tempfile
import time
from contextlib import closing
from pathlib import Path

import app
import workflow


def seed():
    cutoff = time.time()
    area = workflow.AREAS[0]
    examples = [
        ("Архив цифровых чертежей", [9, 9, 10]),
        ("Мониторинг качества воздуха", [9, 8, 10]),
        ("Навигация для кампуса", [8, 8, 9]),
        ("Каталог учебных проектов", [6, 6, 10]),
    ]
    tied_projects = (
        "Электронный журнал лаборатории", "Поиск по библиотеке",
        "Сервис бронирования аудиторий", "Расписание консультаций",
        "Карта доступности кампуса", "Календарь студенческих событий",
        "Портал волонтёров", "Панель учебной аналитики", "Трекер проектных задач",
    )
    examples.extend((title, [7, 7, 7]) for title in tied_projects)
    examples.extend([
        ("База стажировок", [7, 7, 4]),
        ("Учёт оборудования", []),
    ])
    with closing(workflow.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")

        def act(user, action, now, **fields):
            workflow.change(db, user, action, {name: [str(value)] for name, value in fields.items()}, now)

        for index, (title, _) in enumerate(examples):
            act("applicant", "submit", cutoff - 60 + index, title=title, area=area,
                description=f"Демонстрационная заявка на разработку проекта «{title}».")
        act("holder", "deadline", cutoff, minutes=0)
        workflow.schedule(db, cutoff)
        ids = {row["title"]: row["id"] for row in db.execute("SELECT id, title FROM applications")}
        for title, values in examples:
            if not values:
                continue
            assignments = db.execute("SELECT expert FROM assignments WHERE application = ? ORDER BY expert",
                                     (ids[title],)).fetchall()
            for assignment, value in zip(assignments, values):
                act(assignment["expert"], "score", cutoff, application=ids[title],
                    value=value, comment="Демонстрационная оценка.")

        pending_id = ids[examples[-1][0]]
        # Формируем рейтинг завершённого набора и затем добавляем учебный пример экспертизы.
        db.execute("UPDATE applications SET status = 'REJECTED' WHERE id = ?", (pending_id,))
        act("holder", "rank", cutoff)
        db.execute("UPDATE applications SET status = 'DISTRIBUTED' WHERE id = ?", (pending_id,))
        for title, _ in examples[:2]:
            act("holder", "decide", cutoff, application=ids[title], decision="APPROVED")
            act("applicant", "report", cutoff, application=ids[title],
                content="Подготовлен и испытан прототип. Результаты испытаний переданы фонду.")
        act("holder", "read", cutoff, application=ids[examples[0][0]])
        experts = db.execute("SELECT expert FROM assignments WHERE application = ? ORDER BY expert",
                             (pending_id,)).fetchall()
    print("Готовая заявка «Учёт оборудования» назначена: " + ", ".join(row["expert"] for row in experts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="techexp-demo-") as folder:
        workflow.DB = Path(folder) / "demo.sqlite3"
        workflow.initialize()
        seed()
        app.main(port=8001)
