import multiprocessing
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from sensor_platform.security.domain import DomainCollector
from sensor_platform.security.usage import UsageStore, Use
from sqlalchemy import create_engine


def wait_for(predicate, seconds=10):
    end = monotonic() + seconds
    while monotonic() < end:
        if predicate():
            return
        sleep(0.025)
    raise AssertionError("timed out waiting for collector state")


def worker(url, pipe):
    collector = DomainCollector(
        UsageStore(create_engine(url, connect_args={"timeout": 0.05})),
        interval=0.05,
        capacity=8,
    )
    collector.relay_key = b"shared synthetic relay key"
    collector.start()
    try:
        while True:
            action, value = pipe.recv()
            if action == "status":
                pipe.send(collector.coverage())
            elif action == "use":
                collector.submit(Use(value, "203.0.113.11"))
                pipe.send(True)
            elif action == "stop":
                return
    finally:
        collector.stop()
        pipe.close()


def exchange(pipe, action, value=None):
    pipe.send((action, value))
    assert pipe.poll(8), "worker did not respond"
    return pipe.recv()


def test_domain_election_forwarding_and_kill_recovery():
    ctx = multiprocessing.get_context("spawn")
    with TemporaryDirectory(prefix="sp-domain-") as work:
        database = f"{work}/domain.db"
        url = f"sqlite:///{database}"
        store = UsageStore(create_engine(url))
        store.migrate()
        workers = []
        try:
            for _ in range(3):
                parent, child = ctx.Pipe()
                process = ctx.Process(target=worker, args=(url, child))
                process.start()
                child.close()
                workers.append((process, parent))

            def owners():
                return [(worker, pipe) for worker, pipe in workers if exchange(pipe, "status")["collector_owner"]]

            wait_for(lambda: len(owners()) == 1)
            first = owners()[0]
            credential = str(uuid4())
            for _process, pipe in workers:
                exchange(pipe, "use", credential)
            wait_for(lambda: store.get(credential)["recent_source_ips"][0]["request_count"] == 3
                     if store.get(credential)["recent_source_ips"] else False)

            first[0].kill()
            first[0].join(5)
            assert first[0].exitcode != 0
            first[1].close()
            workers.remove(first)
            wait_for(lambda: len(owners()) == 1)
            second = owners()[0]
            assert exchange(second[1], "status")["collector_continuity_unknown"]
            with sqlite3.connect(database) as blocker:
                blocker.execute("BEGIN IMMEDIATE")
                for _ in range(16):
                    exchange(second[1], "use", credential)
                wait_for(lambda: exchange(second[1], "status")["collection_status"] == "storage unavailable")
                status = exchange(second[1], "status")
                assert status["worker_dropped_since_start"] + status["dropped_since_start"] > 0
                blocker.rollback()
            wait_for(lambda: exchange(second[1], "status")["last_flush"] is not None)
            second[1].send(("stop", None))
            second[0].join(8)
            assert second[0].exitcode == 0
            second[1].close()
            workers.remove(second)
            wait_for(lambda: len(owners()) == 1)
            exchange(workers[0][1], "use", credential)
            wait_for(lambda: store.get(credential)["recent_source_ips"][0]["request_count"] > 3)
        finally:
            for process, pipe in workers:
                if process.is_alive():
                    pipe.send(("stop", None))
                    process.join(5)
                if process.is_alive():
                    process.kill()
                    process.join()
                pipe.close()


def test_storage_recovers_pending_batch_without_new_input():
    """A short lock delay preserves the original batch and its audit events."""
    from sensor_platform.security.audit import AuditStore
    from sensor_platform.security.usage import Failure, UsageCollector

    with TemporaryDirectory(prefix="sp-pending-") as work:
        database = f"{work}/pending.db"
        engine = create_engine(f"sqlite:///{database}", connect_args={"timeout": 0.02})
        store, audit = UsageStore(engine), AuditStore(engine)
        store.migrate()
        audit.migrate()
        collector = UsageCollector(store, capacity=8, interval=0.02, retry_window=2, audit=audit)
        credential = str(uuid4())
        with sqlite3.connect(database) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            collector.submit(Use(credential, "203.0.113.11"))
            collector.submit(Failure(401))
            collector.submit(Failure(401))
            collector.start()
            try:
                wait_for(lambda: collector.storage_unavailable)
                assert collector.dropped == 0
                blocker.rollback()
                wait_for(lambda: collector.last_flush is not None)
            finally:
                collector.stop(wait=True)
        assert store.get(credential)["recent_source_ips"][0]["request_count"] == 1
        assert [event.count for event in audit.recent(10)] == [2]
        assert collector.dropped == 0
