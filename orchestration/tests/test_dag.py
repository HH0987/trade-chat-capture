"""The DAG loads cleanly, is wired as intended, and runs end to end against a real database.

Needs Airflow installed (requirements-airflow.txt); CI runs it in its own job.
"""

import json
from pathlib import Path

import pendulum
import pytest

airflow = pytest.importorskip("airflow")
from airflow.models import DagBag  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def dag():
    bag = DagBag(dag_folder=str(ROOT / "orchestration" / "dags"))
    assert bag.import_errors == {}
    return bag.get_dag("tradechat_nightly")


def test_dag_is_wired_as_intended(dag):
    assert set(dag.task_ids) == {"search_index", "topic_tags", "reconcile", "daily_report"}
    assert dag.get_task("reconcile").upstream_task_ids == {"search_index", "topic_tags"}
    assert dag.get_task("daily_report").upstream_task_ids == {"reconcile"}
    assert dag.catchup is False and dag.max_active_runs == 1
    assert all(t.retries == 2 for t in dag.tasks)


def test_dag_runs_end_to_end(dag, tmp_path, monkeypatch):
    from tradechat.confirms import generate_confirms
    from tradechat.documents import DocumentStore
    from tradechat.physical.schema import Thread
    from tradechat.pipeline import build_book
    from tradechat.schema import TradeTicket
    from tradechat.store import TradeStore

    db = f"sqlite:///{tmp_path}/book.db"
    rows = [json.loads(line) for line in open(ROOT / "data" / "test_set.jsonl")]
    store = TradeStore(db)
    store.reset()
    build_book(store, rows, [TradeTicket.model_validate(r["truth"]) for r in rows], "truth")
    store.load_confirms(generate_confirms(rows)[0])
    for line in list(open(ROOT / "data" / "physical_test.jsonl"))[:20]:
        DocumentStore(store).save_thread(Thread.model_validate(json.loads(line)["thread"]))

    monkeypatch.setenv("AIRFLOW_VAR_TRADECHAT_DB_URL", db)
    monkeypatch.setenv("AIRFLOW_VAR_TRADECHAT_REPORT_DIR", str(tmp_path / "reports"))
    run = dag.test(logical_date=pendulum.datetime(2026, 12, 10, 18, 30, tz="Europe/London"))
    assert run.state == "success", [(ti.task_id, ti.state) for ti in run.get_task_instances()]
    assert (tmp_path / "reports" / "book_2026-12-10.xlsx").exists()
    from tradechat.tagging import TagStore

    assert TagStore(store).coverage()["complete"]
