"""`testenv shots` of the booster page draws the booster its mockup shows."""

import json
import sys
from pathlib import Path

import pytest

from mtg_collector.services.pack_generator import PackGenerator

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import shots_serve  # noqa: E402


@pytest.mark.parametrize("page", ["/crack?set=isd", "/sheets?set=isd"])
def test_the_mockups_seed_draws_the_mockups_pack(tmp_path, page):
    data = json.loads((ROOT / "tests" / "fixtures" / "shots-boosters.json").read_text())
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, [page])

    pack = PackGenerator(db).generate_pack("isd", "draft", seed=data["seed"])

    assert pack["variant_weight"] == 9
    drawn = [(c["collector_number"], c["sheet_name"]) for c in pack["cards"]]
    assert drawn == [(c["cn"], c["sheet"]) for c in data["pack"]]


def test_the_sheets_are_answered_in_the_order_they_were_imported(tmp_path):
    db = tmp_path / "c.sqlite"
    shots_serve.build_db(db, ["/sheets"])

    sheets = PackGenerator(db).get_sheet_data("isd", "draft")["sheets"]

    assert list(sheets) == ["sfcCommon", "basic", "sfcUncommon", "dfc", "sfcRareMythic", "foil"]
