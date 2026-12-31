from datetime import date

import pytest

from zdi.public_data import choose_expiration


def test_choose_expiration_selects_only_same_day():
    assert choose_expiration(
        ["2027-01-04", "2027-01-02", "2027-01-03"],
        date(2027, 1, 3),
    ) == "2027-01-03"


@pytest.mark.parametrize("expirations", [["2027-01-01"], ["2027-01-03"], []])
def test_choose_expiration_raises_when_same_day_is_unavailable(expirations):
    with pytest.raises(ValueError, match="No same-day SPX expiration"):
        choose_expiration(expirations, date(2027, 1, 2))
