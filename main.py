import subprocess
import time
import statistics
import re
import shutil
import sys
import argparse
import signal
import threading
import json
import queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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


def run_web(window_size, interval, host, port):
    state_lock = threading.Lock()
    state = {"rssi": None, "std": 0, "status": "Collecting...", "history": []}
    clients_lock = threading.Lock()
    clients = []

    def broadcast(payload):
        data = json.dumps(payload, separators=(",", ":")).encode()
        with clients_lock:
            dead = []
            for q in clients:
                try:
                    q.put_nowait(data)
                except Exception:
                    dead.append(q)
            for q in dead:
                try:
                    clients.remove(q)
                except ValueError:
                    pass

    def monitor_loop():
        window = []
        while True:
            rssi = get_rssi()
            if rssi is not None:
                window.append(rssi)
                if len(window) > window_size:
                    window.pop(0)
                std = round(statistics.stdev(window), 2) if len(window) > 1 else 0
                status = detect_motion(window)
            else:
                std = round(statistics.stdev(window), 2) if len(window) > 1 else 0
                status = detect_motion(window) if window else "Collecting..."

            with state_lock:
                state["rssi"] = rssi
                state["std"] = std
                state["status"] = status
                state["history"] = window[-window_size:]
                snapshot = dict(state)

            broadcast(snapshot)
            time.sleep(interval)

    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Wi‑Fi Motion UI</title>
  <style>
    body {{ font-family: -apple-system, system-ui, Segoe UI, Roboto, Helvetica, Arial, sans-serif; margin: 0; background: #0b0f17; color: #e7eaf0; }}
    .wrap {{ max-width: 900px; margin: 0 auto; padding: 24px; }}
    .grid {{ display: grid; gap: 16px; grid-template-columns: 1fr; }}
    @media (min-width: 820px) {{ .grid {{ grid-template-columns: 1.2fr 0.8fr; align-items: start; }} }}
    .card {{ background: #111829; border: 1px solid rgba(255,255,255,0.06); border-radius: 14px; padding: 16px; }}
    .title {{ display: flex; gap: 12px; align-items: center; justify-content: space-between; }}
    .pill {{ padding: 6px 10px; border-radius: 999px; font-weight: 600; font-size: 12px; background: rgba(255,255,255,0.06); }}
    .big {{ font-size: 40px; line-height: 1.0; margin: 10px 0 0; }}
    .meta {{ opacity: 0.75; font-size: 14px; }}
    .row {{ display: flex; gap: 12px; align-items: baseline; flex-wrap: wrap; }}
    .bar {{ height: 10px; width: 100%; background: rgba(255,255,255,0.08); border-radius: 999px; overflow: hidden; margin-top: 12px; }}
    .bar > div {{ height: 100%; width: 0%; background: linear-gradient(90deg, #37d7ff, #8b5cf6, #fb7185); transition: width 120ms linear; }}
    .person {{ width: 220px; height: 220px; margin: 10px auto 0; display: grid; place-items: center; }}
    .person svg {{ width: 180px; height: 180px; }}
    .shake {{ animation: shake 240ms linear infinite; transform-origin: 50% 60%; }}
    @keyframes shake {{
      0% {{ transform: translateX(0) rotate(0deg); }}
      25% {{ transform: translateX(-4px) rotate(-2deg); }}
      50% {{ transform: translateX(0) rotate(0deg); }}
      75% {{ transform: translateX(4px) rotate(2deg); }}
      100% {{ transform: translateX(0) rotate(0deg); }}
    }}
    canvas {{ width: 100%; height: 160px; background: rgba(255,255,255,0.04); border-radius: 12px; }}
    .muted {{ opacity: 0.6; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="title">
      <div>
        <div class="meta">Wi‑Fi RSSI motion monitor</div>
        <div class="row">
          <div class="pill" id="conn">Connecting…</div>
          <div class="pill muted">window={window_size}</div>
          <div class="pill muted">interval={interval}s</div>
        </div>
      </div>
      <div class="pill muted">http://{host}:{port}</div>
    </div>

    <div class="grid" style="margin-top:16px;">
      <div class="card">
        <div class="meta">Person movement (derived from Wi‑Fi signal variation)</div>
        <div class="big" id="status">Collecting…</div>
        <div class="row" style="margin-top:8px;">
          <div class="meta">RSSI: <span id="rssi">—</span> dBm</div>
          <div class="meta">StdDev: <span id="std">0</span></div>
        </div>
        <div class="bar"><div id="level"></div></div>
        <div class="person">
          <svg viewBox="0 0 120 120" fill="none" xmlns="http://www.w3.org/2000/svg">
            <g id="avatar">
              <circle cx="60" cy="26" r="12" stroke="rgba(255,255,255,0.9)" stroke-width="6"/>
              <path d="M60 40 L60 78" stroke="rgba(255,255,255,0.9)" stroke-width="8" stroke-linecap="round"/>
              <path d="M60 52 L36 64" stroke="rgba(255,255,255,0.9)" stroke-width="8" stroke-linecap="round"/>
              <path d="M60 52 L84 64" stroke="rgba(255,255,255,0.9)" stroke-width="8" stroke-linecap="round"/>
              <path d="M60 78 L44 104" stroke="rgba(255,255,255,0.9)" stroke-width="8" stroke-linecap="round"/>
              <path d="M60 78 L76 104" stroke="rgba(255,255,255,0.9)" stroke-width="8" stroke-linecap="round"/>
            </g>
          </svg>
        </div>
        <div class="meta muted">Tip: the “person” shakes more when movement is detected.</div>
      </div>

      <div class="card">
        <div class="meta">Signal history</div>
        <div style="margin-top:10px;">
          <canvas id="chart" width="800" height="320"></canvas>
        </div>
        <div class="meta muted" style="margin-top:10px;" id="msg"></div>
      </div>
    </div>
  </div>

  <script>
    const conn = document.getElementById('conn');
    const statusEl = document.getElementById('status');
    const rssiEl = document.getElementById('rssi');
    const stdEl = document.getElementById('std');
    const levelEl = document.getElementById('level');
    const avatar = document.getElementById('avatar');
    const msgEl = document.getElementById('msg');

    const canvas = document.getElementById('chart');
    const ctx = canvas.getContext('2d');

    function clamp(x, a, b) {{ return Math.max(a, Math.min(b, x)); }}

    function draw(history) {{
      const w = canvas.width;
      const h = canvas.height;
      ctx.clearRect(0, 0, w, h);
      ctx.fillStyle = 'rgba(255,255,255,0.03)';
      ctx.fillRect(0, 0, w, h);

      if (!history || history.length < 2) {{
        ctx.fillStyle = 'rgba(255,255,255,0.6)';
        ctx.font = '20px system-ui';
        ctx.fillText('Collecting…', 24, 48);
        return;
      }}

      const minV = Math.min(...history);
      const maxV = Math.max(...history);
      const pad = 24;
      const x0 = pad, y0 = pad, x1 = w - pad, y1 = h - pad;

      ctx.strokeStyle = 'rgba(255,255,255,0.08)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let i = 0; i <= 4; i++) {{
        const y = y0 + (y1 - y0) * (i / 4);
        ctx.moveTo(x0, y);
        ctx.lineTo(x1, y);
      }}
      ctx.stroke();

      ctx.strokeStyle = 'rgba(55,215,255,0.95)';
      ctx.lineWidth = 3;
      ctx.beginPath();
      for (let i = 0; i < history.length; i++) {{
        const t = i / (history.length - 1);
        const x = x0 + (x1 - x0) * t;
        const v = history[i];
        const y = y1 - (y1 - y0) * (v - minV) / (maxV - minV || 1);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }}
      ctx.stroke();

      ctx.fillStyle = 'rgba(255,255,255,0.7)';
      ctx.font = '14px system-ui';
      ctx.fillText(`min ${{minV}} dBm`, x0, y1 + 18);
      ctx.fillText(`max ${{maxV}} dBm`, x1 - 90, y1 + 18);
    }}

    const es = new EventSource('/events');
    es.onopen = () => {{ conn.textContent = 'Live'; conn.style.background = 'rgba(34,197,94,0.18)'; }};
    es.onerror = () => {{ conn.textContent = 'Disconnected'; conn.style.background = 'rgba(239,68,68,0.18)'; }};
    es.onmessage = (ev) => {{
      let data;
      try {{ data = JSON.parse(ev.data); }} catch {{ return; }}

      statusEl.textContent = data.status || '—';
      stdEl.textContent = (data.std ?? 0).toFixed ? (data.std).toFixed(2) : (data.std ?? 0);

      if (data.rssi === null || data.rssi === undefined) {{
        rssiEl.textContent = '—';
        msgEl.textContent = 'RSSI not available. You may need to run this with sudo.';
      }} else {{
        rssiEl.textContent = data.rssi;
        msgEl.textContent = '';
      }}

      const std = Number(data.std ?? 0);
      const pct = clamp((std / 6) * 100, 0, 100);
      levelEl.style.width = pct.toFixed(0) + '%';

      const movement = (data.status || '').toLowerCase().includes('movement');
      if (movement) avatar.classList.add('shake'); else avatar.classList.remove('shake');

      draw(data.history || []);
    }};
  </script>
</body>
</html>"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/" or self.path.startswith("/index.html"):
                body = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path.startswith("/events"):
                q = queue.Queue(maxsize=20)
                with clients_lock:
                    clients.append(q)

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                with state_lock:
                    initial = json.dumps(state, separators=(",", ":")).encode()
                try:
                    self.wfile.write(b"data: " + initial + b"\n\n")
                    self.wfile.flush()
                except Exception:
                    with clients_lock:
                        if q in clients:
                            clients.remove(q)
                    return

                try:
                    while True:
                        try:
                            data = q.get(timeout=15)
                            self.wfile.write(b"data: " + data + b"\n\n")
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except Exception:
                    pass
                finally:
                    with clients_lock:
                        if q in clients:
                            clients.remove(q)
                return

            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    t = threading.Thread(target=monitor_loop, daemon=True)
    t.start()

    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"Open http://{host}:{port}  (Ctrl+C to stop)")
    httpd.serve_forever()


def main():
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)

    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", action="store_true")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--window", type=int, default=10)
    parser.add_argument("--single-line", action="store_true")
    args = parser.parse_args()

    if args.web:
        run_web(window_size=args.window, interval=args.interval, host=args.host, port=args.port)
    elif args.ui:
        run_ui(window_size=args.window, interval=args.interval)
    else:
        run_console(window_size=args.window, interval=args.interval, single_line=args.single_line)


if __name__ == "__main__":
    main()
