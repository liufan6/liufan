"""replay_engine_v1 修复件（本地副本，供回传豆包）：
R-1 TP1 腿 R 按实际成交价 _t1 计算（原用 cfg tp1_r 配置值，跳空改善被忽略、价与 R 不自洽）。
R-2 分批后保本止损只许收紧（原无条件覆盖，可放松已被 swing 收紧的止损）。
R-3 同根仲裁：开盘已越 TP1/目标时开盘成交优先于盘中止损触价（原 stop 恒优先）。
用法：在 replay_one 中替换对应片段；此处给出等价纯函数与自检。
"""
def r_from_price(side, entry, rp, px):
    return (px - entry) / rp if side == "long" else (entry - px) / rp

def total_r_fixed(side, entry, rp, split, filled_tp1, t1_px, exit_px):
    r_exit = r_from_price(side, entry, rp, exit_px)
    if not filled_tp1:
        return r_exit
    r_tp1 = r_from_price(side, entry, rp, t1_px)  # R-1：实际成交价
    return split * r_tp1 + (1 - split) * r_exit

def be_stop_fixed(side, stop_cur, entry, be_r, rp):
    be = entry - be_r * rp if side == "long" else entry + be_r * rp
    return max(stop_cur, be) if side == "long" else min(stop_cur, be)  # R-2：只收紧

def open_fills_first(side, bar_open, tp1):
    """R-3：开盘价已越过 TP1（限价单开盘即可成交）→ 该根先判 TP1 成交，再判盘中止损。"""
    return bar_open >= tp1 if side == "long" else bar_open <= tp1

if __name__ == "__main__":
    # R-1：多头 entry=100 rp=2，TP1 计划 1.0R(=102)，跳空成交 103 → 实际 1.5R
    assert abs(total_r_fixed("long", 100, 2, 0.5, True, 103, 100) - 0.75) < 1e-9
    assert abs(total_r_fixed("long", 100, 2, 1.0, True, 103, 103) - 1.5) < 1e-9  # split=1 用实际价
    # R-2：swing 已把止损收到 99.5，保本线 99.0 → 不得放松
    assert be_stop_fixed("long", 99.5, 100, 0.5, 2) == 99.5
    assert be_stop_fixed("long", 98.0, 100, 0.5, 2) == 99.0
    assert be_stop_fixed("short", 100.5, 100, 0.5, 2) == 100.5
    # R-3
    assert open_fills_first("long", 102.5, 102) and not open_fills_first("long", 101, 102)
    print("fix_replay selftest OK")
