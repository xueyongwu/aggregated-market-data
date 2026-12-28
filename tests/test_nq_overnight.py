"""NQ 隔夜窗口逻辑自检(合成 bar, 不联网): python -m tests.test_nq_overnight

覆盖 overnight() 的四条分支: 完整点、CME 假日跳过、过 15:00 换窗、周末不换窗,
外加 fetch_bars() 的重试(失败后成功 / 试满仍抛)。
"""
import pandas as pd

from pipeline.stock import nq_overnight
from pipeline.stock.nq_overnight import fetch_bars, overnight

MON, TUE, WED, SAT = (pd.Timestamp(f"2026-07-{d}") for d in (20, 21, 22, 25))


def bars(*pairs):
    """[("2026-07-20 15:00", 100.0), ...] -> overnight() 要的 DataFrame。"""
    return pd.DataFrame({"dt": pd.to_datetime([t for t, _ in pairs]),
                         "price": [p for _, p in pairs]})


def test_complete_point():
    """前一交易日 15:00 -> 当日 9:30, 取窗口内最后一根。"""
    items = overnight(bars(("2026-07-20 15:00", 100.0),
                           ("2026-07-21 06:00", 100.5),
                           ("2026-07-21 09:30", 101.0)), [MON, TUE])
    assert len(items) == 1, items
    it = items[0]
    assert (it["d"], it["base"], it["pct"]) == ("2026-07-21", 100.0, 1.0), it
    assert "partial" not in it, it
    assert it["path"][0] == ["07-20 15:00", 0.0], it["path"]      # 基准点归零
    assert it["path"][-1] == ["07-21 09:30", 1.0], it["path"]


def test_cme_holiday_skipped():
    """当日晨间无 bar(美国假日) -> 该日不出点, 并在末条挂 next 供次日开盘切窗。"""
    items = overnight(bars(("2026-07-20 15:00", 100.0),
                           ("2026-07-21 09:30", 101.0)), [MON, TUE, WED])
    assert [it["d"] for it in items] == ["2026-07-21"], items
    assert items[-1]["next"] == ["2026-07-22 15:00", 101.0], items


def test_cme_early_close_holiday_sets_next():
    """平安夜提前收盘 + 圣诞 A股开市但 CME 全休 -> 不丢完整点, 且挂 next=[12-25 15:00, 02:14价]。"""
    thu = pd.Timestamp("2026-12-24")
    fri = pd.Timestamp("2026-12-25")
    wed = pd.Timestamp("2026-12-23")
    items = overnight(bars(("2026-12-23 15:00", 100.0),
                           ("2026-12-24 09:30", 101.43),
                           ("2026-12-24 15:00", 102.0),
                           ("2026-12-25 02:14", 102.5)), [wed, thu, fri])
    assert len(items) == 1, items
    it = items[0]
    assert (it["d"], it["pct"]) == ("2026-12-24", 1.43), it
    assert "partial" not in it, it
    assert it["next"] == ["2026-12-25 15:00", 102.5], it


def test_rebase_after_1500():
    """已越过更晚的 A 股 15:00 -> 半程点用新基准(不再挂在旧窗口右边界)。"""
    items = overnight(bars(("2026-07-20 15:00", 100.0),
                           ("2026-07-21 15:00", 102.0),
                           ("2026-07-21 16:00", 103.0)), [MON])
    assert len(items) == 1, items
    it = items[0]
    assert it["partial"] is True and it["base"] == 102.0, it   # 102 而非 100
    assert (it["pct"], it["t"]) == (0.98, "2026-07-21 16:00"), it


def test_weekend_not_rebase():
    """周末的 15:00 不是 A 股收盘, 不能当新基准。"""
    items = overnight(bars(("2026-07-20 15:00", 100.0),
                           ("2026-07-25 15:00", 110.0),
                           ("2026-07-25 16:00", 111.0)), [MON])
    assert len(items) == 1 and items[0]["base"] == 100.0, items
    assert items[0]["pct"] == 11.0, items


class FakeResp:
    """新浪正常响应: jsonp 包一层, minLine_1d 每行尾部 [-5]=价 [-1]=时间戳。"""
    text = ('var t=({"minLine_1d":[["2026-07-21","0","CME","",'
            '"100.0","0","0","0","2026-07-21 06:00:00"]]});')

    def raise_for_status(self): pass


def fake_get(fails):
    """前 fails 次抛错, 之后返回正常响应; 顺带记录实际调用次数。"""
    calls = []

    def get(*a, **kw):
        calls.append(1)
        if len(calls) <= fails:
            raise RuntimeError("boom")
        return FakeResp()
    return get, calls


def patched(get, fn):
    """替掉 requests.get 与 sleep(免得测试真等), 跑完还原。"""
    old_get, old_sleep = nq_overnight.requests.get, nq_overnight.time.sleep
    nq_overnight.requests.get, nq_overnight.time.sleep = get, lambda s: None
    try:
        return fn()
    finally:
        nq_overnight.requests.get, nq_overnight.time.sleep = old_get, old_sleep


def test_fetch_retries_then_succeeds():
    """前两次失败第三次成功 -> 正常出 bar, 不抛。"""
    get, calls = fake_get(fails=2)
    df = patched(get, fetch_bars)
    assert len(calls) == 3, calls
    assert df["price"].tolist() == [100.0], df
    assert df["dt"].tolist() == [pd.Timestamp("2026-07-21 06:00")], df


def test_fetch_raises_after_all_tries():
    """次次失败 -> 试满 3 次后抛出(CI 该步红掉, 不静默写空)。"""
    get, calls = fake_get(fails=99)
    try:
        patched(get, fetch_bars)
    except RuntimeError:
        assert len(calls) == 3, calls
    else:
        raise AssertionError("试满仍应抛错")


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


if __name__ == "__main__":
    main()
