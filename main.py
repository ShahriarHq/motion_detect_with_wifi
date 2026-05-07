import subprocess
import time
import statistics
import re
import shutil
import sys
import argparse
import signal

try:
    import curses
except Exception:
    curses = None

def get_rssi():
    def run(cmd):
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode(errors="ignore")

    airport_candidates = [
        shutil.which("airport"),
        "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport",
    ]
    for airport in airport_candidates:
        if not airport:
            continue
        try:
            result = run([airport, "-I"])
            match = re.search(r"agrCtlRSSI:\s*(-?\d+)", result)
            if match:
                return int(match.group(1))
        except Exception:
            pass

    try:
        result = run(["wdutil", "info"])
        match = re.search(r"RSSI\s*:\s*(-?\d+)", result)
        if match:
            return int(match.group(1))

        if "usage: sudo wdutil" in result:
            try:
                result = run(["sudo", "-n", "wdutil", "info"])
                match = re.search(r"RSSI\s*:\s*(-?\d+)", result)
                if match:
                    return int(match.group(1))
            except Exception:
                pass

            if sys.stdin.isatty():
                result = run(["sudo", "wdutil", "info"])
                match = re.search(r"RSSI\s*:\s*(-?\d+)", result)
                if match:
                    return int(match.group(1))
    except Exception:
        pass

    return None


def detect_motion(window):
    if len(window) < 5:
        return "Collecting..."

    std_dev = statistics.stdev(window)

    if std_dev < 1:
        return "No movement"
    elif std_dev < 3:
        return "Minor movement"
    else:
        return "Movement detected"


def sparkline(values, width=40):
    if not values:
        return ""

    blocks = "▁▂▃▄▅▆▇█"
    if len(values) > width:
        values = values[-width:]

    vmin = min(values)
    vmax = max(values)
    if vmin == vmax:
        return blocks[0] * len(values)

    out = []
    for v in values:
        idx = int((v - vmin) / (vmax - vmin) * (len(blocks) - 1))
        if idx < 0:
            idx = 0
        elif idx >= len(blocks):
            idx = len(blocks) - 1
        out.append(blocks[idx])
    return "".join(out)


def run_console(window_size, interval, single_line):
    window = []

    print("Starting RSSI monitoring...\n")

    while True:
        try:
            rssi = get_rssi()

            if rssi is not None:
                window.append(rssi)

                if len(window) > window_size:
                    window.pop(0)

                std = round(statistics.stdev(window), 2) if len(window) > 1 else 0
                status = detect_motion(window)
                line = f"RSSI: {rssi} dBm | StdDev: {std} | {status}"
                if single_line:
                    print("\r" + line.ljust(80), end="", flush=True)
                else:
                    print(line)
            else:
                if single_line:
                    print("\rFailed to read RSSI".ljust(80), end="", flush=True)
                else:
                    print("Failed to read RSSI")

            time.sleep(interval)
        except BrokenPipeError:
            return


def run_ui(window_size, interval):
    if curses is None:
        raise RuntimeError("curses is not available on this Python installation")

    window = []

    def loop(stdscr):
        curses.curs_set(0)
        stdscr.nodelay(True)

        while True:
            ch = stdscr.getch()
            if ch in (ord("q"), ord("Q")):
                return

            rssi = get_rssi()
            if rssi is not None:
                window.append(rssi)
                if len(window) > window_size:
                    window.pop(0)

            std = round(statistics.stdev(window), 2) if len(window) > 1 else 0
            status = detect_motion(window) if window else "Collecting..."

            stdscr.erase()
            stdscr.addstr(0, 0, "Live RSSI motion monitor (press q to quit)")
            if rssi is None:
                stdscr.addstr(2, 0, "RSSI: (failed to read)")
            else:
                stdscr.addstr(2, 0, f"RSSI: {rssi} dBm")
            stdscr.addstr(3, 0, f"StdDev: {std}")
            stdscr.addstr(4, 0, f"Status: {status}")
            stdscr.addstr(6, 0, f"History: {sparkline(window, width=50)}")
            if window:
                stdscr.addstr(7, 0, f"Min/Max: {min(window)} / {max(window)}  (window={len(window)}/{window_size})")
            stdscr.refresh()
            time.sleep(interval)

    curses.wrapper(loop)


def main():
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)

    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", action="store_true")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--window", type=int, default=10)
    parser.add_argument("--single-line", action="store_true")
    args = parser.parse_args()

    if args.ui:
        run_ui(window_size=args.window, interval=args.interval)
    else:
        run_console(window_size=args.window, interval=args.interval, single_line=args.single_line)


if __name__ == "__main__":
    main()
