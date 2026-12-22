"""The app, commands in a terminal, the AI in the background and the scheduled report can change the data at the same
time. None of them may undo what another one has just done."""

import errno
import subprocess
import sys
import threading

import pandas as pd
import pytest

from fintrack import locking
from fintrack.categorize import (
    load_annotations,
    load_merchants,
    load_overrides,
    save_annotations,
    save_merchants,
    save_overrides,
    upsert_merchants,
)
from fintrack.cli import main
from fintrack.importer import run_import
from fintrack.ledger import load_imports, load_ledger
from fintrack.locking import data_lock
from fintrack.server import ROUTES, App
from fintrack.util import FileLockedError

NAMES = ["RAHUL SHARMA", "SWIGGY", "PRIYA NAIR", "BALAJI STORES", "ANKIT VERMA"]


def statement(folder, month):
    """One payment to each of NAMES; the balance carries on from the month before."""
    balance = 100_000 - 1500 * month
    lines = ["Account No.,XXXXXX7777", f"Opening Balance,{balance}.00", "", "Date,Description,Debit,Credit,Balance"]
    for i, name in enumerate(NAMES, 1):
        balance -= 100 * i
        lines.append(f"{i:02d}-{month:02d}-2026,UPI/{name}/{month}{i}/UPI,{100 * i}.00,,{balance}.00")
    path = folder / f"2026-{month:02d}.csv"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


@pytest.fixture
def cfg(project, tmp_path):
    """May is imported, and June waits in the inbox."""
    run_import(project, [statement(tmp_path, 5)])
    statement(project.inbox_dir, 6)
    return project


def txn(cfg, key, month=5):
    led = load_ledger(cfg)
    return led.loc[(led["orig_key"] == key) & led["date"].str.startswith(f"2026-{month:02d}"), "txn_id"].iat[0]


class Theirs:
    """What another program does: it labels a payee, corrects and annotates a transaction, and imports July."""

    def __init__(self, cfg, tmp_path):
        self.cfg, self.txn, self.july = cfg, txn(cfg, "ANKITVERMA"), statement(tmp_path, 7)
        self.done = False

    def happen(self):
        self.done = True
        with data_lock(self.cfg):
            label = {"key": "PRIYANAIR", "name": "PRIYA NAIR", "category": "Travel", "source": "user"}
            save_merchants(self.cfg, upsert_merchants(load_merchants(self.cfg), [label]))
            rows = [{"txn_id": self.txn, "category": "Travel", "note": "", "tags": "theirs"}]
            save_overrides(self.cfg, pd.concat([load_overrides(self.cfg), pd.DataFrame(rows)], ignore_index=True))
            save_annotations(self.cfg, pd.concat([load_annotations(self.cfg), pd.DataFrame(rows)], ignore_index=True))
        run_import(self.cfg, [self.july])

    def assert_still_there(self):
        assert self.done
        m = load_merchants(self.cfg).set_index("key")
        assert (m.loc["PRIYANAIR", "category"], m.loc["PRIYANAIR", "source"]) == ("Travel", "user")
        assert load_overrides(self.cfg).set_index("txn_id").loc[self.txn, "category"] == "Travel"
        assert "2026-07.csv" in set(load_imports(self.cfg)["file_name"])
        led = load_ledger(self.cfg)
        assert led["date"].str.startswith("2026-07").sum() == len(NAMES)
        assert set(led.loc[led["counterparty_key"] == "PRIYANAIR", "category"]) == {"Travel"}
        mine = led[led["txn_id"] == self.txn].iloc[0]
        assert (mine["category"], mine["tags"]) == ("Travel", "theirs")


@pytest.fixture
def theirs(cfg, tmp_path):
    return Theirs(cfg, tmp_path)


@pytest.fixture
def just_before_our_lock(monkeypatch, theirs):
    """The other program is a moment faster: it changes the data right before ours gets the lock."""
    real = locking.DataLock._acquire

    def acquire(self):
        monkeypatch.setattr(locking.DataLock, "_acquire", real)
        theirs.happen()
        return real(self)

    def arm():
        monkeypatch.setattr(locking.DataLock, "_acquire", acquire)
    return arm


# every way to change something in the app, with what to send
IN_THE_APP = {
    "save_settings": {"budgets": {"Groceries": 5000}},
    "label_payee": {"key": "BALAJISTORES", "category": "Shopping"},
    "do_import": {},
    "create_category": {"name": "Pets"},
    "update_category": {"name": "Groceries", "new_name": "Food at home"},
    "delete_category": {"name": "Shopping", "move_to": "Groceries"},
    "rename_payee": {"key": "SWIGGY", "name": "Swiggy food"},
    "merge_payees": {"keys": ["SWIGGY", "BALAJISTORES"]},
    "unmerge_payee": {"key": "RAHULSHARMA"},
    "not_duplicates": {"keys": ["SWIGGY", "BALAJISTORES"]},
    "bulk_category": {"ids": ["SWIGGY", "BALAJISTORES"], "category": "Shopping"},
    "add_rule": {"text": "SWIGGY", "category": "Groceries"},
    "delete_rule": {"index": 0},
    "dismiss_alert": {"id": "abc"},
    "set_tags": {"ids": ["SWIGGY"], "add": ["trip"]},
    "save_view": {"name": "Mine", "params": {"q": "swiggy"}},
    "delete_view": {"id": "abc"},
}
TESTED_BELOW = {"start_ai", "undo"}
CHANGE_NOTHING = {"ask", "report"}


def test_the_list_is_complete():
    assert {name for verb, _, name in ROUTES if verb == "POST"} == {*IN_THE_APP, *TESTED_BELOW, *CHANGE_NOTHING}


@pytest.mark.parametrize("name", [*IN_THE_APP, "set_category", "set_note"])
def test_a_change_in_the_app_keeps_the_others(cfg, theirs, just_before_our_lock, name):
    app = App(cfg)
    app.merge_payees({"keys": ["RAHULSHARMA"], "into": "SWIGGY"})
    just_before_our_lock()
    if name in IN_THE_APP:
        body = dict(IN_THE_APP[name])
        if "ids" in body:
            body["ids"] = [txn(cfg, key) for key in body["ids"]]
        getattr(app, name)(body)
    else:
        getattr(app, name)(txn(cfg, "SWIGGY"), {"category": "Shopping", "note": "ours"})
    theirs.assert_still_there()


@pytest.mark.parametrize("command", ["import --no-llm", "categorize --no-llm", "label SWIGGY Shopping", "set TXN Shopping",
                                     "review"])
def test_a_command_keeps_the_others(cfg, theirs, just_before_our_lock, monkeypatch, command):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    answers = iter(["Shopping", "q"])  # to `fin review`: a label for the first payee, that's all
    monkeypatch.setattr("rich.console.Console.input", lambda *_a, **_k: next(answers))
    just_before_our_lock()
    assert main(["--project", str(cfg.root), *command.replace("TXN", txn(cfg, "SWIGGY")).split()]) == 0
    theirs.assert_still_there()


# --------------------------------------------------------------------------- the AI takes its time

@pytest.fixture
def slow_model(monkeypatch):
    """Something happens while the model is thinking."""
    class Model:
        model = "fake"
        meanwhile = staticmethod(lambda: None)

        def __init__(self, _cfg):
            pass

        def ensure_ready(self):
            pass

        def chat_json(self, _system, user, _schema, max_tokens=None):
            Model.meanwhile()
            lines = user.split("Counterparties:\n")[1].splitlines()
            return {"results": [{"id": i, "category": "Shopping", "confidence": 0.9} for i in range(1, len(lines) + 1)]}

    monkeypatch.setattr("fintrack.llm.Ollama", Model)
    monkeypatch.setattr("fintrack.cli.Ollama", Model)
    return Model


def label_in_the_app(cfg):
    app = App(cfg)
    app.start_ai({})
    for t in threading.enumerate():
        if t.daemon and t is not threading.current_thread() and "work" in t.name:
            t.join(20)
    assert app.job["state"] == "done" and app.job["error"] is None, app.job
    return app.job["labelled"]


def label_with_a_command(cfg):
    assert main(["--project", str(cfg.root), "categorize"]) == 0


@pytest.mark.parametrize("label", [label_in_the_app, label_with_a_command])
@pytest.mark.parametrize("when", ["while it thinks", "just before it saves"])
def test_what_you_do_while_the_ai_is_labelling_is_kept(cfg, theirs, slow_model, just_before_our_lock, label, when):
    """The rows of a statement imported meanwhile used to vanish, although it counted as imported."""
    slow_model.meanwhile = theirs.happen if when == "while it thinks" else just_before_our_lock
    label(cfg)
    theirs.assert_still_there()
    led = load_ledger(cfg)
    assert set(led.loc[led["counterparty_key"] == "RAHULSHARMA", "category_source"]) == {"llm"}  # July's row as well


def test_a_category_renamed_while_the_ai_is_labelling(cfg, slow_model):
    slow_model.meanwhile = lambda: App(cfg).update_category({"name": "Shopping", "new_name": "Things"})
    label_with_a_command(cfg)
    assert "Shopping" not in set(load_merchants(cfg)["category"])  # it doesn't exist any more


def test_undo_keeps_what_the_ai_has_labelled_since(cfg, slow_model):
    app = App(cfg)
    app.label_payee({"key": "RAHULSHARMA", "category": "Travel"})
    label_with_a_command(cfg)
    app.undo({})
    m = load_merchants(cfg).set_index("key")
    assert "RAHULSHARMA" not in m.index and m.loc["PRIYANAIR", "category"] == "Shopping"
    led = load_ledger(cfg).set_index("counterparty_key")
    assert led.loc["RAHULSHARMA", "category"] == "People" and led.loc["PRIYANAIR", "category"] == "Shopping"
    app.label_payee({"key": "PRIYANAIR", "category": "Travel"})
    app.undo({})
    again = load_merchants(cfg)
    assert sorted(zip(again["key"], again["category"])) == sorted(m["category"].items())


# --------------------------------------------------------------------------- two programs, two threads, one file

@pytest.fixture
def other_program(cfg):
    """Another process that has the lock until its input is closed."""
    code = ("import sys; from pathlib import Path; from fintrack.config import load_config; from fintrack.locking import "
            "data_lock\nwith data_lock(load_config(Path(sys.argv[1]))): print('locked', flush=True); sys.stdin.read()")
    proc = subprocess.Popen([sys.executable, "-c", code, str(cfg.root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True)
    assert proc.stdout.readline().strip() == "locked"
    yield proc
    proc.kill()
    proc.communicate()


def test_a_program_waits_for_the_other_one(cfg, other_program):
    done = []
    ours = threading.Thread(target=lambda: done.append(main(["--project", str(cfg.root), "label", "SWIGGY", "Shopping"])))
    ours.start()
    ours.join(1)
    assert not done and load_merchants(cfg).empty
    other_program.stdin.close()
    ours.join(20)
    assert done == [0] and load_merchants(cfg)["category"].tolist() == ["Shopping"]


def test_it_says_so_if_it_has_to_give_up(cfg, other_program, monkeypatch, capsys):
    monkeypatch.setattr(locking, "WAIT_SECONDS", 0.2)
    label = ["--project", str(cfg.root), "label", "SWIGGY", "Shopping"]
    assert main(label) == 1
    assert "Another fintrack window" in capsys.readouterr().out
    assert load_merchants(cfg).empty
    assert main(["--project", str(cfg.root), "import", "--dry-run"]) == 0  # saves nothing, so it needn't wait
    with pytest.raises(FileLockedError, match="Try again in a moment"):
        App(cfg).label_payee({"key": "SWIGGY", "category": "Shopping"})
    assert load_merchants(cfg).empty  # nothing is half done
    other_program.kill()  # even a program that crashed doesn't leave the data locked
    other_program.wait()
    monkeypatch.setattr(locking, "WAIT_SECONDS", 10)
    done = []
    later = threading.Thread(target=lambda: done.append(main(label)), daemon=True)  # nor does our attempt
    later.start()
    later.join(20)
    assert done == [0]


def test_threads_wait_for_each_other(cfg):
    order = []
    inside = threading.Event()

    def second():
        inside.wait()
        with data_lock(cfg):
            order.append("second")

    t = threading.Thread(target=second)
    t.start()
    with data_lock(cfg):
        with data_lock(cfg):  # a change can be made of others
            inside.set()
        t.join(0.3)
        order.append("first")
    t.join(10)
    assert order == ["first", "second"]


def test_a_drive_without_locks(cfg, monkeypatch):
    def unsupported(_fd):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(locking, "_lock", unsupported)
    monkeypatch.setattr(locking, "_unlock", unsupported)
    assert main(["--project", str(cfg.root), "label", "SWIGGY", "Shopping"]) == 0


def test_the_same_file_imported_twice_at_once(cfg, monkeypatch):
    from fintrack import importer

    june = cfg.inbox_dir / "2026-06.csv"
    read = importer.parse_statement

    def while_reading(*args, **kwargs):
        stmt = read(*args, **kwargs)
        monkeypatch.setattr(importer, "parse_statement", read)
        assert run_import(cfg, [june], from_inbox=True)[0][0].status == "imported"
        return stmt

    monkeypatch.setattr(importer, "parse_statement", while_reading)
    results, _ = run_import(cfg, [june], from_inbox=True)
    assert [(r.status, r.added) for r in results] == [("skipped", 0)] and results[0].message.startswith("already imported")
    assert len(load_imports(cfg)) == 2 and len(load_ledger(cfg)) == 2 * len(NAMES)
    assert len(list(cfg.archive_dir.rglob("*2026-06.csv"))) == 1 and not june.exists()
