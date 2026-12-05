#!/usr/bin/env python3
"""Make the README media in docs/readme/ from sample data.

The real wifi_diag code runs against fake command output (made-up SSIDs,
documentation IPs and MACs), so no real network data goes into the images.

Usage: uv run --with playwright scripts/readme_media.py
Needs Chromium (CHROMIUM, default /usr/bin/chromium), jq, ImageMagick and
ffmpeg with libwebp.
"""

from __future__ import annotations

import contextlib
import html
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "readme"
sys.path.insert(0, str(ROOT))
import wifi_diag  # noqa: E402

LOAD_SECONDS = 6

# Two runs on one made-up home network: before and after the router fixes.
# MACs are from 00:00:5E:00:53:00/24 (RFC 7042); public IPs are from RFC 5737.
SCENARIOS = {
    "before": {
        "retries": 21840,
        "hop2": "192.168.0.1",  # ISP gateway behind the home router: Double NAT
        "dns_ms": {"127.0.0.53": 39.0, "192.168.1.1": 41.0, "1.1.1.1": 14.0, "8.8.8.8": 19.0},
        "idle": {"eth0": {"gw": 0.6, "net": 11.2}, "wlan0": {"gw": 9.8, "net": 17.4}},
        "load": {
            "eth0": {"down": 938.0, "up": 912.0, "down_bloat": 4.1, "up_bloat": 6.3},
            "wlan0": {"down": 84.6, "up": 61.2, "down_bloat": 22.5, "up_bloat": 48.7},
        },
    },
    "after": {
        "retries": 1320,
        "hop2": "203.0.113.1",
        "dns_ms": {"127.0.0.53": 12.0, "192.168.1.1": 9.0, "1.1.1.1": 14.0, "8.8.8.8": 19.0},
        "idle": {"eth0": {"gw": 0.5, "net": 10.9}, "wlan0": {"gw": 2.1, "net": 12.6}},
        "load": {
            "eth0": {"down": 941.0, "up": 915.0, "down_bloat": 3.8, "up_bloat": 5.9},
            "wlan0": {"down": 612.4, "up": 488.9, "down_bloat": 5.2, "up_bloat": 7.4},
        },
    },
}

IP_ROUTE = (
    "default via 192.168.1.1 dev eth0 proto dhcp src 192.168.1.20 metric 100\n"
    "default via 192.168.1.1 dev wlan0 proto dhcp src 192.168.1.21 metric 600\n"
    "192.168.1.0/24 dev eth0 proto kernel scope link src 192.168.1.20 metric 100\n"
)
IW_DEV = "phy#0\n\tInterface wlan0\n\t\ttype managed\n"
IW_LINK = (
    "Connected to 00:00:5e:00:53:01 (on wlan0)\n"
    "\tSSID: HomeNet\n\tfreq: 5180.0\n\tsignal: -48 dBm\n"
    "\trx bitrate: 866.7 MBit/s VHT-MCS 9 80MHz short GI VHT-NSS 2\n"
    "\ttx bitrate: 780.0 MBit/s VHT-MCS 8 80MHz short GI VHT-NSS 2\n"
)
IW_INFO = "Interface wlan0\n\ttype managed\n\tchannel 36 (5180 MHz), width: 80 MHz, center1: 5210 MHz\n"
NMCLI = "\n".join(
    [
        r"*:00\:00\:5E\:00\:53\:01:HomeNet:36:5180 MHz:780 Mbit/s:92:WPA3",
        r" :00\:00\:5E\:00\:53\:02:HomeNet:6:2437 MHz:195 Mbit/s:78:WPA3",
        r" :00\:00\:5E\:00\:53\:10:ISP-Gateway:36:5180 MHz:540 Mbit/s:70:WPA2",
        r" :00\:00\:5E\:00\:53\:11:ISP-Gateway:6:2437 MHz:130 Mbit/s:66:WPA2",
        r" :00\:00\:5E\:00\:53\:20:Neighbor-5G:149:5745 MHz:540 Mbit/s:31:WPA2",
        r" :00\:00\:5E\:00\:53\:21:Neighbor:1:2412 MHz:130 Mbit/s:28:WPA2",
        r" :00\:00\:5E\:00\:53\:22:Cafe-Guest:6:2437 MHz:65 Mbit/s:22:WPA2",
    ]
)


def ping_summary(avg: float, count: int) -> str:
    return (
        f"{count} packets transmitted, {count} received, 0% packet loss, time {count * 200}ms\n"
        f"rtt min/avg/max/mdev = {avg * 0.8:.3f}/{avg:.3f}/{avg * 1.7:.3f}/{avg * 0.15:.3f} ms\n"
    )


def arg_after(cmd: list[str], flag: str) -> str | None:
    return cmd[cmd.index(flag) + 1] if flag in cmd else None


def install_fakes(sc: dict) -> None:
    """Replace the system calls in wifi_diag with sample output for one scenario."""
    clock = SimpleNamespace(now=1000.0)
    loaded_pings: dict[str, int] = {}

    def run_cmd(cmd: list[str], timeout: float = 15.0) -> tuple[int, str, str]:
        name = cmd[0]
        if cmd[:2] == ["ip", "route"]:
            return 0, IP_ROUTE, ""
        if name == "iw" and cmd[1:] == ["dev"]:
            return 0, IW_DEV, ""
        if name == "iw" and cmd[-1] == "link":
            return 0, IW_LINK, ""
        if name == "iw" and cmd[-1] == "info":
            return 0, IW_INFO, ""
        if name == "iw" and cmd[-1] == "dump":
            return 0, (
                f"Station 00:00:5e:00:53:01 (on wlan0)\n\ttx packets:\t120000\n\ttx retries:\t{sc['retries']}\n"
                "\ttx failed:\t12\n\tbeacon loss:\t0\n\trx drop misc:\t3\n\tWMM/WME:\tyes\n\tMFP:\tno\n"
                "\tconnected time:\t3600 seconds\n"
            ), ""
        if name == "nmcli":
            return 0, NMCLI, ""
        if name == "sysctl":
            return 0, "net.ipv4.tcp_ecn = 2\nnet.core.default_qdisc = fq_codel\n", ""
        if name == "ping":
            target, iface = cmd[-1], arg_after(cmd, "-I") or "eth0"
            if "-t" in cmd:  # one hop of the short traceroute
                hops = ["192.168.1.1", sc["hop2"], "198.51.100.1", "198.51.100.9"]
                ttl = int(arg_after(cmd, "-t"))
                if ttl <= len(hops):
                    return 1, f"From {hops[ttl - 1]} icmp_seq=1 Time to live exceeded\n", ""
                return 0, "64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=11.0 ms\n", ""
            idle = sc["idle"][iface]
            avg = idle["gw"] if target == "192.168.1.1" else idle["net"]
            return 0, ping_summary(avg, int(arg_after(cmd, "-c"))), ""
        raise RuntimeError(f"no sample output for {cmd}")

    class FakePopen:
        def __init__(self, cmd: list[str], **_: object) -> None:
            self.started = clock.now
            if cmd[0] == "ping":
                iface = arg_after(cmd, "-I")
                n = loaded_pings[iface] = loaded_pings.get(iface, 0) + 1
                load = sc["load"][iface]
                bloat = load["down_bloat"] if n == 1 else load["up_bloat"]
                self.out = ping_summary(sc["idle"][iface]["net"] + bloat, LOAD_SECONDS * 5)
            else:  # curl: one of four streams for LOAD_SECONDS
                iface = arg_after(cmd, "--interface")
                mbps = sc["load"][iface]["up" if "POST" in cmd else "down"]
                self.out = str(int(mbps * 1e6 * LOAD_SECONDS / 8 / 4))

        def communicate(self) -> tuple[str, str]:
            clock.now = max(clock.now, self.started + LOAD_SECONDS)
            return self.out, ""

    class FakeSocket:
        def __init__(self, *_: object) -> None:
            self.server = ""

        def settimeout(self, _: float) -> None:
            pass

        def sendto(self, _: bytes, addr: tuple[str, int]) -> None:
            self.server = addr[0]

        def recvfrom(self, _: int) -> tuple[bytes, tuple[str, int]]:
            clock.now += sc["dns_ms"][self.server] / 1000.0
            return b"", (self.server, 53)

        def close(self) -> None:
            pass

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc)

    def sleep(s: float) -> None:
        clock.now += s

    wifi_diag.run_cmd = run_cmd
    wifi_diag.subprocess = SimpleNamespace(Popen=FakePopen, PIPE=subprocess.PIPE)
    wifi_diag.socket = SimpleNamespace(socket=FakeSocket, AF_INET=0, SOCK_DGRAM=0)
    wifi_diag.time = SimpleNamespace(perf_counter=lambda: clock.now, sleep=sleep)
    wifi_diag.platform = SimpleNamespace(system=lambda: "Linux", platform=lambda: "Linux-6.12.0-x86_64-with-glibc2.40")
    wifi_diag.shutil = SimpleNamespace(which=lambda n: f"/usr/bin/{n}")
    wifi_diag.datetime = FixedDatetime


def run_cli(argv: list[str]) -> str:
    """Run the real CLI entry point and return what it prints (stdout and stderr)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = wifi_diag.main(argv)
    if rc:
        raise RuntimeError(f"wifi_diag {argv} exited {rc}")
    return buf.getvalue().rstrip("\n")


def sample_sessions(work: Path) -> dict[str, list[tuple[str, str]]]:
    os.chdir(work)
    install_fakes(SCENARIOS["before"])
    run_before = run_cli(["run", "--out", "baseline.json"])
    install_fakes(SCENARIOS["after"])
    run_after = run_cli(["run", "--out", "after.json"])
    diff = run_cli(["diff", "baseline.json", "after.json"])
    jq_filter = (
        "{link: .wifi_rf.link | {ssid, signal_dbm, tx_bitrate},\n"
        "  tx_retry_pct: .wifi_rf.station.tx_retry_pct, double_nat_detected,\n"
        "  channels: .wifi_rf.channels | del(.counts_by_band),\n"
        "  wlan0: .load.wlan0 | {downlink_mbps, uplink_mbps,\n"
        "    uplink_bloat_ms: .uplink_loaded_rtt.bloat_ms}}"
    )
    report = subprocess.run(["jq", jq_filter, "baseline.json"], capture_output=True, text=True, check=True).stdout
    shown_filter = f"'{jq_filter}'"
    assert json.loads(report)["double_nat_detected"] is True
    return {
        "run": [("./wifi_diag.py run --out baseline.json", run_before)],
        "report": [(f"jq {shown_filter} baseline.json", report.rstrip("\n"))],
        "diff": [
            ("./wifi_diag.py run --out after.json", run_after),
            ("./wifi_diag.py diff baseline.json after.json", diff),
        ],
    }


THEMES = {
    "light": {"bg": "#f6f7f9", "win": "#ffffff", "bar": "#eef0f3", "border": "#d9dde3", "fg": "#1f2328",
              "dim": "#6e7781", "prompt": "#1a7f37", "accent": "#0969da", "good": "#1a7f37", "warn": "#bc4c00"},
    "dark": {"bg": "#0d1117", "win": "#161b22", "bar": "#1c2128", "border": "#30363d", "fg": "#e6edf3",
             "dim": "#8b949e", "prompt": "#3fb950", "accent": "#58a6ff", "good": "#3fb950", "warn": "#f0883e"},
}
FONT = '"JetBrains Mono", "JetBrainsMono Nerd Font", "DejaVu Sans Mono", monospace'


def color_line(line: str) -> str:
    esc = html.escape(line)
    if line.startswith("[") and "/4]" in line:
        return f'<span class="accent">{esc}</span>'
    if line.startswith("Saved report"):
        return f'<span class="good">{esc}</span>'
    if '"double_nat_detected": true' in line or '"tx_retry_pct": 18' in line:
        return f'<span class="warn">{esc}</span>'
    if line.startswith("|") and "**" in line:
        return f'<span class="good">{esc}</span>'
    return esc


def terminal_html(blocks: list[tuple[str, str]], theme: str, width: int, typed: int | None = None,
                  shown_lines: int | None = None) -> str:
    """A terminal window. `typed` and `shown_lines` cut the last block for animation frames."""
    t = THEMES[theme]
    body: list[str] = []
    for i, (cmd, out) in enumerate(blocks):
        last = i == len(blocks) - 1
        c = cmd if not (last and typed is not None) else cmd[:typed]
        cursor = '<span class="cursor"></span>' if last and typed is not None and typed < len(cmd) else ""
        body.append(f'<div><span class="prompt">$</span> <b>{html.escape(c)}</b>{cursor}</div>')
        if last and typed is not None and typed < len(cmd):
            break
        lines = out.split("\n")
        if last and shown_lines is not None:
            lines = lines[:shown_lines]
        body.append("<div>" + "\n".join(color_line(x) for x in lines) + "</div>")
        if not last:
            body.append("<div>&nbsp;</div>")
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;background:{t['bg']};}}
.win{{margin:28px;width:{width}px;background:{t['win']};border:1px solid {t['border']};border-radius:12px;
  overflow:hidden;box-shadow:0 10px 30px rgba(0,0,0,{'.35' if theme == 'dark' else '.10'});}}
.bar{{height:36px;background:{t['bar']};border-bottom:1px solid {t['border']};display:flex;align-items:center;
  padding:0 14px;gap:8px;font:500 13px system-ui,sans-serif;color:{t['dim']};}}
.dot{{width:12px;height:12px;border-radius:50%;}}
.title{{flex:1;text-align:center;margin-right:52px;}}
pre{{margin:0;padding:18px 20px 22px;font:14px/1.55 {FONT};color:{t['fg']};white-space:pre;}}
.prompt{{color:{t['prompt']};font-weight:700}} .accent{{color:{t['accent']}}} .good{{color:{t['good']}}}
.warn{{color:{t['warn']}}} .dim{{color:{t['dim']}}}
.cursor{{display:inline-block;width:8px;height:16px;background:{t['fg']};vertical-align:-3px;margin-left:1px}}
</style></head><body><div class="win" id="win"><div class="bar">
<span class="dot" style="background:#ff5f57"></span><span class="dot" style="background:#febc2e"></span>
<span class="dot" style="background:#28c840"></span><span class="title">wifi-diag</span></div>
<pre>{''.join(body)}</pre></div></body></html>"""


def banner_html(shot_uri: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;width:1280px;height:560px;background:transparent;}}
.b{{position:relative;width:1280px;height:560px;border-radius:24px;overflow:hidden;
  background:radial-gradient(900px 500px at 100% 0%,rgba(63,185,80,.18),transparent 60%),
  radial-gradient(700px 400px at 0% 100%,rgba(88,166,255,.14),transparent 60%),#0d1117;
  font-family:Inter,system-ui,sans-serif;color:#e6edf3;}}
.grid{{position:absolute;inset:0;background-image:linear-gradient(rgba(255,255,255,.035) 1px,transparent 1px),
  linear-gradient(90deg,rgba(255,255,255,.035) 1px,transparent 1px);background-size:40px 40px;}}
.l{{position:absolute;left:84px;top:130px;width:520px;}}
.name{{display:flex;align-items:center;gap:16px;font-size:30px;font-weight:600;color:#c9d1d9}}
.icon{{width:52px;height:52px;border-radius:12px;background:#161b22;border:1px solid #30363d;display:flex;
  align-items:center;justify-content:center}}
h1{{margin:34px 0 0;font-size:64px;line-height:1.02;letter-spacing:-2px;font-weight:800}}
h1 span{{color:#3fb950}}
p{{margin:26px 0 0;font-size:23px;line-height:1.45;color:#8b949e}}
.shot{{position:absolute;right:-40px;top:86px;width:660px;}}
</style></head><body><div class="b"><div class="grid"></div>
<div class="l"><div class="name"><div class="icon"><svg width="30" height="30" viewBox="0 0 24 24" fill="none"
 stroke="#3fb950" stroke-width="2.2" stroke-linecap="round"><path d="M2 8.5a15 15 0 0 1 20 0"/><path d="M5 12a10 10 0 0 1 14 0"/>
<path d="M8.5 15.5a5 5 0 0 1 7 0"/><circle cx="12" cy="19" r="1.2" fill="#3fb950"/></svg></div>wifi-diag</div>
<h1>Find what slows<br><span>your Wi-Fi.</span></h1>
<p>Measure the link, fix the router, then prove the change. Linux and macOS.</p></div>
<img class="shot" src="{shot_uri}"></div></body></html>"""


def main() -> int:
    from playwright.sync_api import sync_playwright

    chromium = os.environ.get("CHROMIUM", "/usr/bin/chromium")
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wifi-diag-media-") as tmp_s:
        tmp = Path(tmp_s)
        cwd = os.getcwd()
        sessions = sample_sessions(tmp)
        os.chdir(cwd)
        widths = {"run": 760, "report": 760, "diff": 760}

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium, headless=True)
            page = browser.new_page(viewport={"width": 900, "height": 600}, device_scale_factor=2)

            def shoot(markup: str, out: Path) -> None:
                page.set_content(markup)
                page.locator("#win").screenshot(path=str(out), omit_background=True)

            for name, blocks in sessions.items():
                for theme in THEMES:
                    shoot(terminal_html(blocks, theme, widths[name]), OUT / f"{name}-{theme}.png")

            # Banner: dark diff capture next to the claim.
            import base64

            uri = "data:image/png;base64," + base64.b64encode((OUT / "diff-dark.png").read_bytes()).decode()
            page.set_viewport_size({"width": 1280, "height": 560})
            page.set_content(banner_html(uri))
            page.wait_for_load_state("load")
            page.screenshot(path=str(OUT / "banner.png"), omit_background=True)

            # Demo: type the run command, show each stage, then the diff. 20 fps.
            page.set_viewport_size({"width": 900, "height": 600})
            frames = tmp / "frames"
            frames.mkdir()
            n = 0

            def hold(markup: str, count: int) -> None:
                nonlocal n
                first = frames / f"{n:05d}.png"
                page.set_content(markup)
                page.locator("#win").screenshot(path=str(first))
                n += 1
                for _ in range(count - 1):
                    shutil.copyfile(first, frames / f"{n:05d}.png")
                    n += 1

            # Fixed height for all frames: the tallest screen.
            h = 0.0
            for blocks in (sessions["run"], sessions["diff"]):
                page.set_content(terminal_html(blocks, "dark", 760))
                h = max(h, page.locator("#win").bounding_box()["height"])
            pad = f"<style>.win{{min-height:{int(h)}px}}</style>"

            def term(blocks: list[tuple[str, str]], **kw: int | None) -> str:
                return terminal_html(blocks, "dark", 760, **kw).replace("</head>", pad + "</head>")

            screens = [sessions["run"], sessions["diff"]]
            for screen in screens:
                for j in range(1, len(screen) + 1):
                    blocks = screen[:j]
                    cmd = blocks[-1][0]
                    for i in range(0, len(cmd) + 1, 2):
                        hold(term(blocks, typed=i), 1)
                    hold(term(blocks, shown_lines=0), 6)
                    lines = blocks[-1][1].split("\n")
                    step = 12 if len(lines) < 8 else 3
                    for k in range(1, len(lines) + 1):
                        hold(term(blocks, shown_lines=k), step)
                    hold(term(blocks), 20)
            hold(term(screens[-1]), 60)
            browser.close()

        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-framerate", "20", "-i", str(frames / "%05d.png"),
             "-vf", "scale=760:-2:flags=lanczos", "-c:v", "libwebp_anim", "-lossless", "1", "-quality", "82", "-loop", "0",
             str(OUT / "demo.webp")],
            check=True,
        )
    for f in sorted(OUT.iterdir()):
        subprocess.run(["magick", "mogrify", "-strip", str(f)], check=True) if f.suffix == ".png" else None
        print(f"{f.relative_to(ROOT)}  {f.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
