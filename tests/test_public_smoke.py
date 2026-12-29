from datetime import date

import pytest

from scripts.check_public import choose_expiration


def test_choose_expiration_prefers_today_then_nearest_future():
    assert choose_expiration(
        ["2027-01-04", "2027-01-02", "2027-01-03"],
        date(2027, 1, 3),
    ) == "2027-01-03"


def test_choose_expiration_raises_when_only_past_dates_exist():
    with pytest.raises(ValueError, match="no expiration today or later"):
        choose_expiration(["2027-01-01"], date(2027, 1, 2))
