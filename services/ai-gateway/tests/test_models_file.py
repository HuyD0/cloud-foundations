"""The models chosen in ai-gateway/models.auto.tfvars must be ones the service can use.

The service refuses to work with a model it has no price for, because it could not count the
spending. Without this test that would show only after the change was live.
"""

import re
import sys
from pathlib import Path

import pytest
from service.prices import NAMES, PRICES

FILE = Path(__file__).resolve().parents[3] / "ai-gateway" / "models.auto.tfvars"


sys.path.insert(0, str(FILE.parents[1] / "local" / "gateway"))
import provision  # noqa: E402


def chosen(text):
    lines = [line.split("#", 1)[0] for line in text.splitlines()]
    return re.findall(r'"([^"]*)"', "\n".join(lines))


def test_every_chosen_model_has_a_price():
    models = chosen(FILE.read_text(encoding="utf-8"))
    assert models, "no model found in the file"
    assert [model for model in models if model not in PRICES] == []


def test_comments_are_not_read_as_choices():
    assert chosen('a = "x"\n# b = "y"\nc = "z" # d = "w"') == ["x", "z"]


def test_the_default_is_one_of_the_cheapest_and_can_be_picked():
    """The owner's rule: nobody pays more than the least until they choose to."""
    models = provision.chosen(FILE.read_text(encoding="utf-8"))
    rates = {m: (PRICES[m].rates.input, PRICES[m].rates.output) for m in models["choices"]}
    default = models["default"]
    assert default in rates and set(rates) <= set(NAMES)
    assert all(rates[default][0] <= i and rates[default][1] <= o for i, o in rates.values())


def test_no_botlane_feature_has_a_model_of_its_own():
    """BotLane's setting covers every feature, so an exception here would be a surprise."""
    models = provision.chosen(FILE.read_text(encoding="utf-8"))
    assert not [name for name in models["by_feature"] if name.startswith("botlane-")]


def test_the_mac_reads_the_same_file():
    text = 'models = {\n default = "a" # "b"\n choices = [\n "a",\n # "x",\n "c"\n ]\n by_feature = { f-one = "d" }\n}'
    assert provision.chosen(text) == {"default": "a", "choices": ["a", "c"], "by_feature": {"f-one": "d"}}


def test_a_quoted_name_is_read_and_an_unread_line_stops_it():
    text = 'models = {\n default = "a"\n choices = ["a"]\n by_feature = { "botlane-ask" = "d", f-two = "e" }\n}'
    assert provision.chosen(text)["by_feature"] == {"botlane-ask": "d", "f-two": "e"}
    for wrong in (text.replace('"d"', "var.other"), text.replace('["a"]', '["a", b]'), text + "\nmore = 1"):
        with pytest.raises(ValueError):
            provision.chosen(wrong)
