import time, datetime, logging, os, sys
import threading
import pandas as pd
import requests
from zoneinfo import ZoneInfo
from kiteconnect import KiteConnect
from config import API_KEY, API_SECRET, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, CAPITAL

# ── CONFIG ────────────────────────────────────────────────────────────────────
TOKEN_FILE   = "permit_token.txt"
LOCK_FILE    = "trading.lock"
ALLOWED_DAYS = ['Tuesday', 'Wednesday', 'Friday']
LEVERAGE     = 4.8
MIN_OR       = 3.00    # minimum opening range size in rupees
IST          = ZoneInfo('Asia/Kolkata')

# ── LOGGING ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    filename='trading.log',
    level=logging.INFO,
    format='%(asctime)s | %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

# ── HELPERS ───────────────────────────────────────────────────────────────────
def now_ist():
    return datetime.datetime.now(IST)

def now_ist_naive():
    return datetime.datetime.now(IST).replace(tzinfo=None)

def fmt_signed(x):
    """Format a rupee amount with an explicit + or - sign.
    A loss now prints '-Rs1,234' instead of hiding the minus."""
    x = int(round(x))
    return f"{'+' if x >= 0 else '-'}Rs{abs(x):,}"

# ── TELEGRAM SEND ─────────────────────────────────────────────────────────────
def send_alert(msg):
    logging.info(msg)
    print(msg)
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": msg}, timeout=5)
    except Exception as e:
        logging.error(f"Telegram failed: {e}")

# ── TELEGRAM HEALTH CHECK LISTENER ───────────────────────────────────────────
# Runs in background thread — replies to STATUS message from you
def telegram_listener(kite_ref, trade_state):
    last_update_id = None
    while True:
        try:
            url    = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates"
            params = {"timeout": 10, "offset": last_update_id}
            resp   = requests.get(url, params=params, timeout=15)
            data   = resp.json()
            for update in data.get("result", []):
                last_update_id = update["update_id"] + 1
                msg = update.get("message", {}).get("text", "").strip().upper()
                if msg == "STATUS":
                    now      = now_ist()
                    token_ok = os.path.exists(TOKEN_FILE)
                    running  = trade_state.get("running", False)
                    trade_on = trade_state.get("trade_placed", False)
                    direction= trade_state.get("direction", "None")
                    status   = (
                        f"✅ Hail Mary Health Check\n"
                        f"   Time: {now.strftime('%H:%M IST %A %d %b %Y')}\n"
                        f"   Server: Online ✅\n"
                        f"   Kite token: {'Valid ✅' if token_ok else 'NOT FOUND ❌'}\n"
                        f"   Script running: {'Yes ✅' if running else 'No ❌'}\n"
                        f"   Trade active: {'Yes — ' + direction if trade_on else 'No'}\n"
                        f"   Capital: Rs{CAPITAL:,} | Leverage: {LEVERAGE}x\n"
                        f"   Min OR: Rs{MIN_OR} | Days: Tue Wed Fri"
                    )
                    send_alert(status)
        except Exception as e:
            logging.warning(f"Listener error: {e}")
        time.sleep(2)

# ── LOCK FILE ─────────────────────────────────────────────────────────────────
def acquire_lock():
    if os.path.exists(LOCK_FILE):
        try:
            with open(LOCK_FILE, 'r') as f:
                old_pid = f.read().strip()
        except:
            old_pid = "unknown"
        send_alert(
            f"⚠️ DUPLICATE INSTANCE BLOCKED\n"
            f"   Another instance (PID {old_pid}) is already running\n"
            f"   This new instance is exiting safely\n"
            f"   If wrong — delete the trading.lock file manually"
        )
        sys.exit(0)
    with open(LOCK_FILE, 'w') as f:
        f.write(str(os.getpid()))
    logging.info(f"Lock acquired. PID: {os.getpid()}")

def release_lock():
    if os.path.exists(LOCK_FILE):
        os.remove(LOCK_FILE)
    logging.info("Lock released.")

# ── KITE LOGIN ────────────────────────────────────────────────────────────────
def get_kite():
    kite  = KiteConnect(api_key=API_KEY)
    token = open(TOKEN_FILE).read().strip()
    kite.set_access_token(token)
    kite.profile()
    return kite

# ── INSTRUMENT TOKEN ──────────────────────────────────────────────────────────
def get_bankbees_token(kite):
    nse = pd.DataFrame(kite.instruments("NSE"))
    row = nse[nse["tradingsymbol"] == "BANKBEES"]
    return int(row.iloc[0]["instrument_token"])

# ── LIVE TRADED PRICE (LTP) ───────────────────────────────────────────────────
def get_ltp(kite, token):
    """Return the current last traded price for the instrument.
    Keyed defensively so a surprise in Kite's response key can't KeyError
    us out of an open position mid-trade."""
    resp = kite.ltp(token)
    node = resp.get(str(token)) or next(iter(resp.values()))
    return float(node["last_price"])

# ── CANDLE DATA ───────────────────────────────────────────────────────────────
def get_candles(kite, token):
    now_naive   = now_ist_naive()
    start_naive = now_naive.replace(hour=9, minute=15, second=0, microsecond=0)
    data = kite.historical_data(token, start_naive, now_naive, "15minute")
    return pd.DataFrame(data)

# ── PLACE ORDER ───────────────────────────────────────────────────────────────
def place_order(kite, direction, units):
    order_id = kite.place_order(
        variety          = kite.VARIETY_REGULAR,
        exchange         = kite.EXCHANGE_NSE,
        tradingsymbol    = "BANKBEES",
        transaction_type = (kite.TRANSACTION_TYPE_BUY if direction == "BUY"
                            else kite.TRANSACTION_TYPE_SELL),
        quantity         = units,
        product          = kite.PRODUCT_MIS,
        order_type       = kite.ORDER_TYPE_MARKET,
        market_protection= 1
    )
    return order_id

# ── GET ACTUAL FILL PRICE ─────────────────────────────────────────────────────
def get_fill_price(kite, order_id, retries=5):
    for _ in range(retries):
        time.sleep(2)
        try:
            history = kite.order_history(order_id)
            for h in reversed(history):
                if h['status'] == 'COMPLETE':
                    return float(h['average_price'])
        except Exception as e:
            logging.warning(f"Fill price fetch failed: {e}")
    return None

# ── BUILD QUAD TRAIL LEVELS ───────────────────────────────────────────────────
def build_trail_levels(entry, initial_stop, target, direction, n_steps=4):
    """
    Divides OR size into (n_steps+1) equal segments.
    Returns list of (trigger_price, new_stop) tuples.
    For BUY:   triggers go UP from entry toward target
               stops go   UP from initial_stop
    For SHORT: triggers go DOWN from entry toward target
               stops go   DOWN from initial_stop
    """
    or_size = abs(target - entry)
    step    = or_size / (n_steps + 1)
    levels  = []
    for k in range(1, n_steps + 1):
        if direction == "BUY":
            trigger  = round(entry        + step * k, 2)
            new_stop = round(initial_stop + step * k, 2)
        else:
            trigger  = round(entry        - step * k, 2)
            new_stop = round(initial_stop - step * k, 2)
        levels.append((trigger, new_stop))
    return levels

# ── MAIN ──────────────────────────────────────────────────────────────────────
def run():
    now = now_ist()

    # ── trading day check ──
    if now.strftime('%A') not in ALLOWED_DAYS:
        send_alert(
            f"😴 Not a trading day — {now.strftime('%A %d %b %Y')}\n"
            f"   Next trading days: Tuesday, Wednesday, Friday\n"
            f"   Hail Mary is resting today."
        )
        return

    # ── acquire lock ──
    acquire_lock()

    # shared state for health check listener
    trade_state = {"running": True, "trade_placed": False, "direction": None}

    # start health check listener in background
    listener_thread = threading.Thread(
        target=telegram_listener,
        args=(None, trade_state),
        daemon=True
    )
    listener_thread.start()

    trade_placed = False
    exit_placed  = False
    direction    = None
    entry_fill   = None
    entry_order  = None
    active_stop  = None
    trail_level  = 0      # which trail step is currently active (0 = none)
    trail_levels = []     # list of (trigger, new_stop) tuples

    try:
        send_alert(f"🚀 Project Hail Mary starting | {now.strftime('%A %d %b %Y %H:%M IST')}")

        # ── connect to Kite ──
        try:
            kite = get_kite()
        except Exception as e:
            send_alert(f"🔴 FATAL: Kite login failed — {e}\nDid you run login.py this morning?")
            return

        token = get_bankbees_token(kite)
        send_alert("✅ Kite connected successfully")

        # ── wait until 9:31:05 AM IST ──
        now        = now_ist()
        target_931 = now.replace(hour=9, minute=31, second=5, microsecond=0)
        while now_ist() < target_931:
            remaining = int((target_931 - now_ist()).total_seconds())
            logging.info(f"Waiting for 9:31 AM IST - {remaining}s left")
            time.sleep(min(60, max(0, remaining)))
            now = now_ist()

        # ── fetch opening range ──
        df    = get_candles(kite, token)
        first = df.iloc[0]

        or_high    = float(first['high'])
        or_low     = float(first['low'])
        or_size    = round(or_high - or_low, 2)
        live_price = float(first['close'])
        units      = int((CAPITAL * LEVERAGE) / live_price)

        # ── min OR filter ──
        if or_size < MIN_OR:
            send_alert(
                f"⬜ OR too tight (Rs{or_size}). Minimum Rs{MIN_OR} required.\n"
                f"   No trade today."
            )
            return

        # ── entry and exit levels ──
        buy_entry  = or_high
        buy_stop   = or_low
        buy_target = round(or_high + or_size, 2)

        sht_entry  = or_low
        sht_stop   = or_high
        sht_target = round(or_low - or_size, 2)

        # ── build trail levels for both directions ──
        buy_trails = build_trail_levels(buy_entry, buy_stop, buy_target, "BUY",   n_steps=4)
        sht_trails = build_trail_levels(sht_entry, sht_stop, sht_target, "SHORT", n_steps=4)

        # ── format trail levels for Telegram ──
        buy_trail_msg = ""
        for k, (trig, stp) in enumerate(buy_trails, 1):
            loss = round(stp - buy_entry, 2)
            buy_trail_msg += f"   Trail {k}: price Rs{trig} -> stop Rs{stp} (loss Rs{loss}/unit)\n"

        sht_trail_msg = ""
        for k, (trig, stp) in enumerate(sht_trails, 1):
            loss = round(sht_entry - stp, 2)
            sht_trail_msg += f"   Trail {k}: price Rs{trig} -> stop Rs{stp} (loss Rs{loss}/unit)\n"

        send_alert(
            f"OR High: Rs{or_high}  |  OR Low: Rs{or_low}  |  Size: Rs{or_size}\n"
            f"Units: {units}  |  Deployed: Rs{int(units * live_price):,}\n\n"
            f"IF BUY (above Rs{buy_entry}):\n"
            f"   Target Rs{buy_target}  |  Initial stop Rs{buy_stop}\n"
            f"{buy_trail_msg}\n"
            f"IF SHORT (below Rs{sht_entry}):\n"
            f"   Target Rs{sht_target}  |  Initial stop Rs{sht_stop}\n"
            f"{sht_trail_msg}"
        )

        # ── main trading loop ──────────────────────────────────────────────────
        while True:
            now = now_ist()

            # ── 3:15 PM force close ──
            if now.time() >= datetime.time(15, 15):
                if trade_placed and not exit_placed:
                    exit_order  = place_order(kite, "SELL" if direction == "BUY" else "BUY", units)
                    exit_placed = True
                    exit_fill   = get_fill_price(kite, exit_order)
                    if exit_fill and entry_fill:
                        gross = round((exit_fill - entry_fill) * units, 2) if direction == "BUY" \
                                else round((entry_fill - exit_fill) * units, 2)
                        send_alert(
                            f"3:15 PM IST — force close\n"
                            f"   Sold @ Rs{exit_fill}\n"
                            f"   Entry Rs{entry_fill}  |  Exit Rs{exit_fill}\n"
                            f"   Trail level reached: {trail_level} of 4\n"
                            f"   Gross P&L: {fmt_signed(gross)}"
                        )
                    else:
                        send_alert("3:15 PM IST — force close executed")
                break

            # ── ENTRY: only look at candles while we are NOT yet in a trade ──
            if not trade_placed:
                df2    = get_candles(kite, token)
                latest = df2.iloc[-1]

                if now.time() >= datetime.time(14, 30):
                    send_alert("No signal by 2:30 PM IST. No trade today.")
                    break

                if float(latest['high']) >= buy_entry:
                    direction    = "BUY"
                    active_stop  = buy_stop
                    trail_levels = buy_trails
                    entry_order  = place_order(kite, "BUY", units)
                    trade_placed = True
                    trade_state["trade_placed"] = True
                    trade_state["direction"]    = "BUY"
                    entry_fill   = get_fill_price(kite, entry_order)
                    slip = round(entry_fill - buy_entry, 2) if entry_fill else 0
                    send_alert(
                        f"BUY {units} units\n"
                        f"   Filled @ Rs{entry_fill} (trigger Rs{buy_entry})\n"
                        f"   Slippage: Rs{slip}\n"
                        f"   Initial stop Rs{buy_stop}  |  Target Rs{buy_target}"
                    )

                elif float(latest['low']) <= sht_entry:
                    direction    = "SHORT"
                    active_stop  = sht_stop
                    trail_levels = sht_trails
                    entry_order  = place_order(kite, "SELL", units)
                    trade_placed = True
                    trade_state["trade_placed"] = True
                    trade_state["direction"]    = "SHORT"
                    entry_fill   = get_fill_price(kite, entry_order)
                    slip = round(sht_entry - entry_fill, 2) if entry_fill else 0
                    send_alert(
                        f"SHORT {units} units\n"
                        f"   Filled @ Rs{entry_fill} (trigger Rs{sht_entry})\n"
                        f"   Slippage: Rs{slip}\n"
                        f"   Initial stop Rs{sht_stop}  |  Target Rs{sht_target}"
                    )

            # ── EXIT: evaluate against the LIVE traded price (LTP), never candles ──
            else:
                # WHY LTP AND NOT CANDLE high/low:
                # Candle extremes can come from price action that happened BEFORE
                # we entered. The opening-range candle's high == our SHORT stop and
                # its low == our BUY stop by definition, so including any candle that
                # still contains the OR candle (or the entry candle's pre-entry wick)
                # falsely fires the stop the instant we open the position.
                # LTP is always the price "right now" — it cannot reference the past.
                try:
                    price = get_ltp(kite, token)
                except Exception as e:
                    logging.warning(f"LTP fetch failed: {e}")
                    time.sleep(10)
                    continue

                if direction == "BUY":
                    # ── update trail levels ──
                    for k, (trigger, new_stop) in enumerate(trail_levels, 1):
                        if price >= trigger and k > trail_level:
                            trail_level = k
                            active_stop = new_stop
                            worst = round((active_stop - (entry_fill or buy_entry)) * units, 0)
                            send_alert(
                                f"TRAIL {k} of 4 ACTIVATED — BUY\n"
                                f"   Price touched Rs{price}\n"
                                f"   Stop moved to Rs{active_stop}\n"
                                f"   Worst case: {fmt_signed(worst)}"
                                + ("\n   One step from target!" if k == 4 else "")
                            )

                    # ── target ──
                    if price >= buy_target:
                        exit_order  = place_order(kite, "SELL", units)
                        exit_placed = True
                        exit_fill   = get_fill_price(kite, exit_order)
                        gross       = round((exit_fill - (entry_fill or buy_entry)) * units, 2) if exit_fill else 0
                        send_alert(
                            f"TARGET HIT — WIN\n"
                            f"   Sold @ Rs{exit_fill}\n"
                            f"   Entry Rs{entry_fill}  |  Exit Rs{exit_fill}\n"
                            f"   Gross P&L: {fmt_signed(gross)}"
                        )

                    # ── active stop ──
                    elif price <= active_stop:
                        exit_order  = place_order(kite, "SELL", units)
                        exit_placed = True
                        exit_fill   = get_fill_price(kite, exit_order)
                        gross       = round((exit_fill - (entry_fill or buy_entry)) * units, 2) if exit_fill else 0
                        label       = f"TRAIL STOP HIT (level {trail_level} of 4)" if trail_level > 0 else "FULL STOP HIT"
                        saved       = round(((entry_fill or buy_entry) - buy_stop - ((entry_fill or buy_entry) - active_stop)) * units, 0) if trail_level > 0 else 0
                        msg         = (
                            f"{label}\n"
                            f"   Sold @ Rs{exit_fill}\n"
                            f"   Entry Rs{entry_fill}  |  Exit Rs{exit_fill}\n"
                            f"   Gross P&L: {fmt_signed(gross)}"
                        )
                        if trail_level > 0 and saved > 0:
                            msg += f"\n   Saved vs full stop: Rs{int(saved):,}"
                        send_alert(msg)

                elif direction == "SHORT":
                    # ── update trail levels ──
                    for k, (trigger, new_stop) in enumerate(trail_levels, 1):
                        if price <= trigger and k > trail_level:
                            trail_level = k
                            active_stop = new_stop
                            worst = round(((entry_fill or sht_entry) - active_stop) * units, 0)
                            send_alert(
                                f"TRAIL {k} of 4 ACTIVATED — SHORT\n"
                                f"   Price touched Rs{price}\n"
                                f"   Stop moved to Rs{active_stop}\n"
                                f"   Worst case: {fmt_signed(worst)}"
                                + ("\n   One step from target!" if k == 4 else "")
                            )

                    # ── target ──
                    if price <= sht_target:
                        exit_order  = place_order(kite, "BUY", units)
                        exit_placed = True
                        exit_fill   = get_fill_price(kite, exit_order)
                        gross       = round(((entry_fill or sht_entry) - exit_fill) * units, 2) if exit_fill else 0
                        send_alert(
                            f"TARGET HIT — WIN\n"
                            f"   Bought back @ Rs{exit_fill}\n"
                            f"   Entry Rs{entry_fill}  |  Exit Rs{exit_fill}\n"
                            f"   Gross P&L: {fmt_signed(gross)}"
                        )

                    # ── active stop ──
                    elif price >= active_stop:
                        exit_order  = place_order(kite, "BUY", units)
                        exit_placed = True
                        exit_fill   = get_fill_price(kite, exit_order)
                        gross       = round(((entry_fill or sht_entry) - exit_fill) * units, 2) if exit_fill else 0
                        label       = f"TRAIL STOP HIT (level {trail_level} of 4)" if trail_level > 0 else "FULL STOP HIT"
                        saved       = round((sht_stop - (entry_fill or sht_entry) - (active_stop - (entry_fill or sht_entry))) * units, 0) if trail_level > 0 else 0
                        msg         = (
                            f"{label}\n"
                            f"   Bought back @ Rs{exit_fill}\n"
                            f"   Entry Rs{entry_fill}  |  Exit Rs{exit_fill}\n"
                            f"   Gross P&L: {fmt_signed(gross)}"
                        )
                        if trail_level > 0 and saved > 0:
                            msg += f"\n   Saved vs full stop: Rs{int(saved):,}"
                        send_alert(msg)

                if exit_placed:
                    break

            time.sleep(10)

    except Exception as e:
        error_msg = (
            f"SCRIPT CRASHED\n"
            f"   Error: {e}\n"
            f"   Trade placed: {trade_placed}\n"
            f"   Exit placed: {exit_placed}\n"
            f"   {'POSITION MAY BE OPEN — CHECK ZERODHA NOW AND CLOSE MANUALLY' if trade_placed and not exit_placed else 'No open position.'}"
        )
        send_alert(error_msg)
        logging.exception("CRASH")

    finally:
        trade_state["running"]     = False
        trade_state["trade_placed"]= False
        release_lock()
        send_alert("SESSION COMPLETE")

if __name__ == "__main__":
    run()
