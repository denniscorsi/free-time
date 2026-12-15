from datetime import timedelta

import pytest

from conftest import BIRTH, TZ
from keeper.ledger import Ledger


def make(tmp_path, daily=10.0, borrow=5.0):
    return Ledger(tmp_path / "ledger.json", BIRTH, daily, borrow)


def at(day, hours=1.0):
    return BIRTH + timedelta(days=day, hours=hours)


def test_fresh_day(tmp_path):
    led = make(tmp_path)
    assert led.left_today(at(0)) == pytest.approx(10.0)
    assert led.can_act(at(0))
    led.record(at(0), 4.0)
    assert led.left_today(at(0)) == pytest.approx(6.0)
    assert led.total == pytest.approx(4.0)


def test_borrowing_and_hard_limit(tmp_path):
    led = make(tmp_path)
    led.record(at(0), 13.0)
    assert led.left_today(at(0)) == pytest.approx(-3.0)
    assert led.can_act(at(0))  # 2 more can be borrowed
    led.record(at(0), 2.0)
    assert not led.can_act(at(0))  # at the limit: asleep until renewal


def test_overspend_comes_out_of_next_day(tmp_path):
    led = make(tmp_path)
    led.record(at(0), 15.0)
    assert led.allowance(1) == pytest.approx(5.0)
    assert led.left_today(at(1)) == pytest.approx(5.0)
    assert led.can_act(at(1))
    # and the day after is back to normal if day 1 stays within its allowance
    led.record(at(1), 5.0)
    assert led.allowance(2) == pytest.approx(10.0)


def test_unused_energy_does_not_roll_over(tmp_path):
    led = make(tmp_path)
    led.record(at(0), 2.0)
    assert led.allowance(1) == pytest.approx(10.0)


def test_one_call_overshooting_the_limit_is_still_repaid(tmp_path):
    led = make(tmp_path)
    led.record(at(0), 17.0)  # 2 past the borrow limit, because a call can't be priced in advance
    assert led.debt_into(1) == pytest.approx(7.0)
    assert led.allowance(1) == pytest.approx(3.0)


def test_debt_larger_than_a_whole_day_carries_further(tmp_path):
    led = make(tmp_path)
    led.record(at(0), 25.0)
    assert led.allowance(1) == 0.0
    assert not led.can_act(at(1)) or led.left_today(at(1)) + led.borrow > 0
    assert led.allowance(2) == pytest.approx(5.0)
    assert led.allowance(3) == pytest.approx(10.0)


def test_chained_borrowing_never_exceeds_one_day_plus_borrow(tmp_path):
    led = make(tmp_path)
    # Spend to the hard limit every day for 9 days.
    for d in range(9):
        room = led.left_today(at(d)) + led.borrow
        led.record(at(d), room)
        assert not led.can_act(at(d))
    # 9 days of energy plus one borrow: 9*10 + 5
    assert led.total == pytest.approx(95.0)


def test_days_and_renewal(tmp_path):
    led = make(tmp_path)
    assert led.day(BIRTH) == 0
    assert led.day(BIRTH - timedelta(hours=3)) == 0  # before birth counts as day 0
    assert led.day(BIRTH + timedelta(hours=23, minutes=59)) == 0
    assert led.day(BIRTH + timedelta(hours=24)) == 1
    assert led.next_renewal(at(0)) == BIRTH + timedelta(days=1)
    assert led.next_renewal(at(3, hours=23.9)) == BIRTH + timedelta(days=4)


def test_readouts(tmp_path):
    led = make(tmp_path)
    assert led.readout(at(0), TZ) == "Energy: $10.00 left today. Resets at 08:00."
    led.record(at(0), 12.5)
    assert led.readout(at(0), TZ) == (
        "Energy: $0.00 left today. Borrowed from tomorrow: $2.50 of $5.00. Resets at 08:00."
    )
    assert led.footer(at(0)) == "[energy: $0.00 left today; $2.50 of $5.00 borrowed from tomorrow]"
    assert led.readout(at(1), TZ) == (
        "Energy: $7.50 left today. Resets at 08:00. ($2.50 of today's was spent yesterday.)"
    )
    assert led.footer(at(1)) == "[energy: $7.50 left today]"


def test_persistence(tmp_path):
    led = make(tmp_path)
    led.record(at(0), 3.25)
    led.record(at(1), 1.5)
    again = make(tmp_path)
    assert again.total == pytest.approx(4.75)
    assert again.left_today(at(1)) == pytest.approx(8.5)


def test_a_granted_request_for_more_energy(tmp_path):
    led = make(tmp_path)
    led.record(at(0), 15.0)  # at the hard limit, asleep
    assert not led.can_act(at(0))
    running = led  # the ledger the keeper's loop holds
    assert make(tmp_path).grant(at(0), 4.0) == pytest.approx(4.0)  # a person runs `keeper grant --usd 4`
    assert running.can_act(at(0))
    assert running.left_today(at(0)) == pytest.approx(-1.0)  # 10 + 4 granted - 15 spent
    # The grant was a gift, not a loan: tomorrow only repays what was borrowed beyond it.
    assert running.allowance(1) == pytest.approx(9.0)
    # A second grant the same day adds up; grants on one day don't touch other days.
    assert make(tmp_path).grant(at(0), 1.0) == pytest.approx(5.0)
    assert running.allowance(1) == pytest.approx(10.0) and running.allowance(2) == pytest.approx(10.0)
    with pytest.raises(ValueError):
        running.grant(at(0), 0)
