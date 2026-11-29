"""Background worker: publishes the outbox to RabbitMQ and sends queued messages.

    uv run python -m app.worker

Run as many as needed; each delivery is processed safely more than once.
"""

import logging
import signal
import threading
import time
import uuid

import pika.exceptions
from sqlalchemy.exc import SQLAlchemyError

import app.db.models  # noqa: F401 - registers every table so foreign keys resolve
from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.session import SessionLocal
from app.modules.automation import engine as automation
from app.modules.campaigns import service as campaigns
from app.modules.messaging import broker
from app.modules.messaging.providers import build_providers
from app.modules.messaging.service import Result, process
from app.modules.notifications import scheduler
from app.modules.search import indexer
from app.modules.tickets import assist

logger = logging.getLogger("crm.worker")
stopping = threading.Event()


def publisher_loop(url: str) -> None:
    while not stopping.is_set():
        try:
            connection = broker.connect(url)
            channel = connection.channel()
            broker.declare(channel)
            channel.confirm_delivery()
            while not stopping.is_set():
                with SessionLocal() as db:
                    sent = broker.publish_pending(db, channel)
                connection.process_data_events(time_limit=0 if sent else 0.5)
            connection.close()
        except (pika.exceptions.AMQPError, SQLAlchemyError, OSError):
            logger.exception("Outbox publisher error; retrying in 2s")
            stopping.wait(2)


def scheduler_loop() -> None:
    """Reminders and the daily digest, every 30 seconds (spec 7 scheduler)."""
    while not stopping.is_set():
        try:
            with SessionLocal() as db:
                scheduler.tick(db)
        except SQLAlchemyError:
            logger.exception("Scheduler tick failed; retrying")
        stopping.wait(30)


def automation_loop() -> None:
    """Matches domain events to active rules and resumes delayed runs (spec 4.6)."""
    while not stopping.is_set():
        try:
            with SessionLocal() as db:
                automation.tick(db)
        except SQLAlchemyError:
            logger.exception("Automation tick failed; retrying")
        stopping.wait(3)


def campaign_loop() -> None:
    """Starts scheduled campaigns and queues running ones in batches (spec 4.5)."""
    while not stopping.is_set():
        try:
            with SessionLocal() as db:
                campaigns.tick(db)
        except SQLAlchemyError:
            logger.exception("Campaign tick failed; retrying")
        stopping.wait(5)


def assist_loop() -> None:
    """Ticket summaries and draft replies from the local model, one at a time."""
    while not stopping.is_set():
        try:
            with SessionLocal() as db:
                busy = assist.tick(db)
        except SQLAlchemyError:
            logger.exception("Ticket assist tick failed; retrying")
            busy = False
        if not busy:
            stopping.wait(2)


def search_loop() -> None:
    """Keeps the search index in step with records and fills in embeddings."""
    last_sweep = 0.0
    while not stopping.is_set():
        busy = False
        try:
            with SessionLocal() as db:
                busy = indexer.tick(db)
                if time.monotonic() - last_sweep > 60:
                    indexer.sweep(db)
                    last_sweep = time.monotonic()
        except SQLAlchemyError:
            logger.exception("Search index tick failed; retrying")
        if not busy:
            stopping.wait(3)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_settings()
    redis = get_redis()
    providers = build_providers(settings)
    url = settings.rabbitmq_url

    def handle(message_id: uuid.UUID) -> Result:
        with SessionLocal() as db:
            return process(db, redis, providers, settings, message_id)

    threading.Thread(target=publisher_loop, args=(url,), daemon=True, name="outbox").start()
    threading.Thread(target=scheduler_loop, daemon=True, name="scheduler").start()
    threading.Thread(target=automation_loop, daemon=True, name="automation").start()
    threading.Thread(target=campaign_loop, daemon=True, name="campaigns").start()
    threading.Thread(target=search_loop, daemon=True, name="search").start()
    if settings.ai_url:
        threading.Thread(target=assist_loop, daemon=True, name="assist").start()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

    while not stopping.is_set():
        try:
            connection = broker.connect(url)
            channel = connection.channel()
            broker.declare(channel)
            logger.info("Worker consuming %s", ", ".join(broker.work_queues()))
            consumer = threading.Thread(target=broker.consume, args=(channel, handle), daemon=True)
            consumer.start()
            while consumer.is_alive() and not stopping.is_set():
                time.sleep(0.5)
            if stopping.is_set():
                connection.add_callback_threadsafe(channel.stop_consuming)
                consumer.join(timeout=5)
                connection.close()
        except pika.exceptions.AMQPError:
            logger.exception("Broker connection lost; reconnecting in 2s")
            stopping.wait(2)
    logger.info("Worker stopped")


if __name__ == "__main__":
    main()
