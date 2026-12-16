"""Worker process: python -m app.worker"""
import logging
import signal
import time

from .db import SessionLocal, init_db
from .jobs import claim, run_job
from .pipeline.llm import Gateway

log = logging.getLogger("worker")
running = True


def _stop(*_):
    global running
    running = False


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    init_db()
    gateway = Gateway()
    log.info("worker started, llm mode=%s providers=%s", gateway.mode, [p.name for p in gateway.providers])
    while running:
        with SessionLocal() as s:
            job = claim(s)
            if job is None:
                time.sleep(1.0)
                continue
            log.info("job %s (%s) attempt %s", job.id, job.kind, job.attempts)
            run_job(s, job, gateway)
            log.info("job %s -> %s", job.id, job.status)


if __name__ == "__main__":
    main()
