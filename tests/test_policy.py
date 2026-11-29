import pytest

from shopassist.policy_search import default_index, load_sections
from shopassist.tools import search_policy


def test_all_policy_sections_load():
    sections = load_sections()
    assert len(sections) >= 20
    assert all(s.text for s in sections)


@pytest.mark.parametrize("question, expected_section", [
    ("How many days do I have to return a product?", "Return window"),
    ("Can I return a gift card?", "Non-returnable items"),
    ("When will my UPI refund arrive?", "Refund timelines"),
    ("Is delivery free?", "Delivery charges"),
    ("Can I change my delivery address?", "Changing the delivery address"),
    ("My phone stopped working after 3 months, is it covered?", "What the warranty covers"),
    ("Money was deducted but no order confirmation", "Payment deducted but order not placed"),
    ("Do you offer EMI?", "No-cost EMI"),
])
def test_policy_search_finds_right_section(question, expected_section):
    top3 = [s.heading for s, _ in default_index().search(question, k=3)]
    assert expected_section in top3, f"{question!r} -> {top3}"


def test_search_policy_tool_shape(anjali):
    r = search_policy(anjali, "refund timelines for card")
    assert r["results"][0]["document"] and r["results"][0]["section"]
    assert search_policy(anjali, "")["error"] == "empty_query"
