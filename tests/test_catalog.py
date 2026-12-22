import pandas as pd
import pytest

from fintrack import catalog
from fintrack.categorize import categorize_ledger, load_categories, load_merchants, save_merchants, upsert_merchants
from fintrack.importer import run_import
from fintrack.ledger import load_ledger, save_ledger


def _statement(path, names):
    lines = ["Account No.,XXXXXX7777", "Opening Balance,100000.00", "", "Date,Description,Debit,Credit,Balance"]
    bal = 100000.0
    for i, (narr, amt) in enumerate(names):
        bal = round(bal - amt, 2)
        lines.append(f"{(i % 28) + 1:02d}-05-2026,{narr},{amt:.2f},,{bal:.2f}")
    path.write_text("\n".join(lines), encoding="utf-8")


@pytest.fixture
def people(project, tmp_path):
    rows = [("UPI/RAHUL SHARMA/1/rent", 15000), ("UPI/RAHUL KUMAR SHARMA/2/UPI", 500), ("UPI/R SHARMA/3/UPI", 200),
            ("UPI/SWIGGY/4/UPI", 300), ("UPI/SWIGGY INSTAMART/5/UPI", 400), ("UPI/PRIYA NAIR/6/UPI", 900),
            ("UPI/PRIYA  NAIR/7/UPI", 100)]
    p = tmp_path / "s.csv"
    _statement(p, rows)
    run_import(project, [p])
    return project


def recat(cfg):
    led, _ = categorize_ledger(cfg, load_ledger(cfg))
    save_ledger(cfg, led)
    return led


def test_duplicate_suggestions(people):
    groups = catalog.duplicate_suggestions(load_ledger(people), people)
    sets = [{m["key"] for m in g["members"]} for g in groups]
    assert {"RAHULSHARMA", "RAHULKUMARSHARMA", "RSHARMA"} in sets
    assert not any({"SWIGGY", "SWIGGYINSTAMART"} <= s for s in sets)  # different services stay apart
    catalog.ignore_duplicates(people, ["RAHULSHARMA", "RAHULKUMARSHARMA", "RSHARMA"])
    assert not catalog.duplicate_suggestions(load_ledger(people), people)


def test_suggestions_use_every_spelling_of_a_merged_payee(project, tmp_path):
    p = tmp_path / "r.csv"
    _statement(p, [("UPI/RAMESH KUMAR/1/rent", 15000), ("UPI/RAMESH KUMAR SHARMA/2/UPI", 500), ("UPI/R SHARMA/3/UPI", 200)])
    run_import(project, [p])
    catalog.merge_payees(project, ["RAMESHKUMAR", "RAMESHKUMARSHARMA"], into="RAMESHKUMAR")
    led = recat(project)
    groups = catalog.duplicate_suggestions(led, project)
    hit = [g for g in groups if {m["key"] for m in g["members"]} == {"RAMESHKUMAR", "RSHARMA"}]
    # "R Sharma" never matched "Ramesh Kumar" itself, only the spelling merged into it
    assert hit and "spelled" in hit[0]["reason"] and "Sharma" in hit[0]["reason"]


def test_separating_a_payee_stops_suggesting_it_again(people):
    catalog.merge_payees(people, ["RAHULSHARMA", "RSHARMA"], into="RAHULSHARMA")
    recat(people)
    catalog.unmerge_payee(people, "RSHARMA")
    led = recat(people)
    sets = [{m["key"] for m in g["members"]} for g in catalog.duplicate_suggestions(led, people)]
    assert not any({"RAHULSHARMA", "RSHARMA"} <= s for s in sets)


def test_merge_keeps_label_and_unmerge_restores(people):
    m = upsert_merchants(load_merchants(people), [{"key": "RAHULKUMARSHARMA", "name": "x", "category": "Rent & Home",
                                                   "source": "user"}])
    save_merchants(people, m)
    catalog.merge_payees(people, ["RAHULSHARMA", "RAHULKUMARSHARMA", "RSHARMA"], into="RAHULSHARMA", name="Rahul (landlord)")
    led = recat(people)
    rahul = led[led["orig_key"].isin(["RAHULSHARMA", "RAHULKUMARSHARMA", "RSHARMA"])]
    assert set(rahul["counterparty_key"]) == {"RAHULSHARMA"}
    assert set(rahul["counterparty"]) == {"RAHUL (LANDLORD)"}
    assert set(rahul["category"]) == {"Rent & Home"}  # label inherited by the merged payee
    catalog.unmerge_payee(people, "RSHARMA")
    led = recat(people)
    assert led.loc[led["orig_key"] == "RSHARMA", "counterparty_key"].iat[0] == "RSHARMA"
    # merging into a payee that was itself merged elsewhere follows the chain
    catalog.merge_payees(people, ["RAHULSHARMA"], into="RSHARMA")
    led = recat(people)
    assert set(led.loc[led["orig_key"] == "RAHULKUMARSHARMA", "counterparty_key"]) == {"RSHARMA"}


def test_category_lifecycle(people):
    catalog.create_category(people, "Pets", "expense", "🐾", "pet food and vet")
    with pytest.raises(catalog.CatalogError):
        catalog.create_category(people, "pets")
    save_merchants(people, upsert_merchants(load_merchants(people), [
        {"key": "PRIYANAIR", "name": "x", "category": "Pets", "source": "user"}]))
    pd.DataFrame([{"category": "Pets", "monthly_budget": "2000"}]).to_csv(people.budgets_csv, index=False)
    catalog.add_text_rule(people, "swiggy instamart", "Pets")
    catalog.update_category(people, "Pets", new_name="Pet care", icon="🐶")
    cats, _ = load_categories(people)
    assert cats["Pet care"].icon == "🐶" and "Pets" not in cats
    led = recat(people)
    assert set(led.loc[led["counterparty_key"] == "PRIYANAIR", "category"]) == {"Pet care"}
    assert led.loc[led["counterparty_key"] == "SWIGGYINSTAMART", "category"].iat[0] == "Pet care"  # rule moved too
    assert "Pet care" in people.budgets_csv.read_text(encoding="utf-8-sig")
    catalog.delete_category(people, "Pet care", move_to="Shopping")
    led = recat(people)
    assert "Pet care" not in set(led["category"])
    assert set(led.loc[led["counterparty_key"] == "PRIYANAIR", "category"]) == {"Shopping"}
    with pytest.raises(catalog.CatalogError):
        catalog.delete_category(people, "Uncategorized", move_to="Shopping")


def test_user_rules_run_first_and_can_be_removed(people):
    catalog.add_text_rule(people, "SWIGGY", "Groceries")  # built-in says Food & Dining
    led = recat(people)
    assert led.loc[led["counterparty_key"] == "SWIGGY", "category"].iat[0] == "Groceries"
    mine = [r for r in catalog.list_rules(people) if r["mine"]]
    assert mine[0]["text"] == "SWIGGY"
    catalog.delete_rule(people, mine[0]["index"])
    led = recat(people)
    assert led.loc[led["counterparty_key"] == "SWIGGY", "category"].iat[0] == "Food & Dining"


def test_server_undo_restores_previous_labels(people):
    from fintrack.server import App

    app = App(people)
    app.merge_payees({"keys": ["PRIYANAIR"], "into": "RAHULSHARMA"})
    assert (load_ledger(people)["counterparty_key"] == "PRIYANAIR").sum() == 0
    app.undo({})
    assert (load_ledger(people)["counterparty_key"] == "PRIYANAIR").sum() == 2


def test_demo_shows_what_a_possible_duplicate_looks_like(imported_project):
    found = catalog.duplicate_suggestions(load_ledger(imported_project), imported_project)
    assert {tuple(sorted(m["name"] for m in g["members"])) for g in found} == {
        ("Ankit Kumar Verma", "Ankit Verma"), ("Manjunath S", "Manjunatha S")}
