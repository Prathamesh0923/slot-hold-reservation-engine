from datetime import datetime, timedelta, timezone

from app import availability as av

UTC = timezone.utc


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def slots(rules, tz, start, end, **overrides):
    options = dict(duration_min=60, step_min=60, capacity=1, buffer_before_min=0,
                   buffer_after_min=0, blackouts=[], busy=[], now=utc(2000, 1, 1))
    options.update(overrides)
    return av.free_slots(rules=rules, tz_name=tz, start=start, end=end, **options)


def daily(opens, closes):
    return [av.WeeklyRule(d, opens * 60, closes * 60) for d in range(7)]


def test_opening_hours_follow_local_time_across_dst():
    # London is UTC+0 on 28 March 2027 before 01:00 and UTC+1 afterwards.
    before = av.open_windows(daily(9, 17), "Europe/London", utc(2027, 3, 27), utc(2027, 3, 28))
    after = av.open_windows(daily(9, 17), "Europe/London", utc(2027, 3, 29), utc(2027, 3, 30))
    assert before[0][0] == utc(2027, 3, 27, 9)
    assert after[0][0] == utc(2027, 3, 29, 8)


def test_short_and_long_dst_days():
    sunday = [av.WeeklyRule(6, 0, 4 * 60)]
    spring = av.open_windows(sunday, "Europe/London", utc(2027, 3, 28), utc(2027, 3, 29))
    autumn = av.open_windows(sunday, "Europe/London", utc(2027, 10, 31), utc(2027, 11, 1))
    assert spring[0][1] - spring[0][0] == timedelta(hours=3)
    assert autumn[0][1] - autumn[0][0] == timedelta(hours=5)


def test_overnight_and_adjacent_windows_merge():
    rules = [av.WeeklyRule(0, 22 * 60, 26 * 60), av.WeeklyRule(1, 2 * 60, 3 * 60)]
    # 4 January 2027 is a Monday.
    assert av.open_windows(rules, "UTC", utc(2027, 1, 5), utc(2027, 1, 6)) == [
        (utc(2027, 1, 4, 22), utc(2027, 1, 5, 3))]


def test_buffers_and_blackouts_remove_slots():
    found = slots(daily(9, 15), "UTC", utc(2027, 1, 4), utc(2027, 1, 5),
                  buffer_before_min=15, buffer_after_min=15,
                  busy=[(1, (utc(2027, 1, 4, 10, 45), utc(2027, 1, 4, 12, 15)))],  # 11:00-12:00
                  blackouts=[(utc(2027, 1, 4, 14), utc(2027, 1, 4, 15))])
    # 10:00 and 12:00 clash with the buffers; 13:00 and 14:00 hit the blackout.
    assert [s.start.hour for s in found] == [9]


def test_pooled_capacity_counts_free_units():
    busy = [(1, (utc(2027, 1, 4, 9), utc(2027, 1, 4, 10)))]
    found = slots(daily(9, 11), "UTC", utc(2027, 1, 4), utc(2027, 1, 5), capacity=2, busy=busy)
    assert [s.units_free for s in found] == [1, 2]


def test_viewer_day_can_span_two_resource_days():
    # A Kolkata (+05:30) resource seen through the 4 January UTC day.
    found = slots(daily(4, 7), "Asia/Kolkata", utc(2027, 1, 4), utc(2027, 1, 5))
    assert [s.start for s in found] == [
        utc(2027, 1, 4, 0, 30), utc(2027, 1, 4, 22, 30), utc(2027, 1, 4, 23, 30)]
