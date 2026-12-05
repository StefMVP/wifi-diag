<p align="center">
  <img src="docs/readme/banner.png" alt="wifi-diag: find what slows your Wi-Fi" width="100%">
</p>

<p align="center">
  <b>Measure your Wi-Fi and home network one stage at a time, then prove each fix.</b><br>
  A Python CLI and an agent skill for Linux and macOS. Wired Ethernet stays connected.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-3fb950?style=flat-square" alt="MIT license">
  <img src="https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-Linux%20%7C%20macOS-8b949e?style=flat-square" alt="Linux and macOS">
  <img src="https://img.shields.io/badge/dependencies-none-58a6ff?style=flat-square" alt="No Python dependencies">
</p>

<p align="center">
  <img src="docs/readme/demo.webp" width="760" alt="A baseline run, a second run after router fixes, and the Before vs. After table">
</p>

## Why

- **Clean numbers.** The stages run one after the other. Idle latency is never measured under load.
- **Ethernet stays up.** On Linux, pings and load streams bind to each interface. Wi-Fi and Ethernet get tested side by side.
- **Real bottlenecks.** It records Wi-Fi retries, crowded channels, Double NAT, slow DNS and bufferbloat.
- **Proof of each fix.** `diff` prints a Before vs. After Markdown table from two reports.
- **One file.** A single Python script with no third-party packages.
- **Agent skill.** The skill tells an agent how to read the report and rank router fixes.

<table>
  <tr>
    <td align="center" width="33%">
      <picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/run-dark.png"><img src="docs/readme/run-light.png" alt="A run that shows the four stages and saves a JSON report"></picture>
      <br><b>Run</b><br><sub>Four stages, one report</sub>
    </td>
    <td align="center" width="33%">
      <picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/report-dark.png"><img src="docs/readme/report-light.png" alt="Report fields for the Wi-Fi link, retries, Double NAT, channels and throughput"></picture>
      <br><b>Report</b><br><sub>JSON for scripts and agents</sub>
    </td>
    <td align="center" width="33%">
      <picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/diff-dark.png"><img src="docs/readme/diff-light.png" alt="A Before vs. After table with throughput, bufferbloat, ping and DNS"></picture>
      <br><b>Diff</b><br><sub>Before and after fixes</sub>
    </td>
  </tr>
</table>

## Quick start

You need Python 3.10+, `ping` and `curl`. On Linux, you also need `ip` and `iw`. `nmcli` adds the scan of nearby networks.

```sh
git clone https://github.com/StefMVP/wifi-diag.git && cd wifi-diag
./wifi_diag.py run --out baseline.json
```

Change the router settings, then run again and compare:

```sh
./wifi_diag.py run --out after.json
./wifi_diag.py diff baseline.json after.json
```

To use the agent skill, copy or link `skills/wifi-diag` into the skills folder of your agent. The skill runs `python3 wifi_diag.py` from this folder.

## Compared with other tools

| Tool | Platforms | Test server | Wi-Fi retries and channel scan | Double NAT and DNS checks |
| --- | --- | --- | --- | --- |
| **wifi-diag** | Linux, macOS | Cloudflare | Linux only | Yes |
| [Speedtest CLI](https://www.speedtest.net/apps/cli) | Windows, macOS, Linux, FreeBSD | Ookla server network | No | No |
| [networkQuality](https://support.apple.com/en-us/101942) | macOS 12+ | Apple, or your own | No | No |
| [iperf3](https://github.com/esnet/iperf) | Linux, macOS, FreeBSD | Your own (required) | No | No |

Use wifi-diag to find why Wi-Fi is slow and to prove each fix. Use Speedtest CLI on Windows. Use iperf3 to measure only your LAN, with a server that you control.

## Configure

```sh
./wifi_diag.py run --iface eth0 --iface wlan0 --ping-count 30 --load-seconds 6 --out report.json
```

- `--out FILE` writes the JSON report to a file. The default is stdout.
- `--iface NAME` tests one interface. Repeat it for more. The default is each interface with a default route.
- `--ping-count N` sets the idle ping packets for each target. The default is 30.
- `--load-seconds N` sets the load test time for each direction. The default is 6.
- `--skip-load` skips the throughput and bufferbloat stage.

<details>
<summary><b>What each stage measures</b></summary>

1. **Wi-Fi link and RF.** Signal, bitrates, channel and width, and TX retries from `iw`. A `nmcli` rescan counts the networks on each channel. It recommends the clearest 2.4 GHz channel (1, 6 or 11) and the clearer 5 GHz group (36-48 or 149-161).
2. **Idle latency and route.** Ping to the gateway and to `1.1.1.1` on each interface. A 5-hop route to `1.1.1.1` shows Double NAT when hops 1 and 2 are both private or CGNAT addresses.
3. **Uncached DNS.** Five random names, so no cache answers, to the local stub (`127.0.0.53`), the router, `1.1.1.1` and `8.8.8.8`.
4. **Load.** Four download streams, then four upload streams, to `speed.cloudflare.com`. A ping to `1.1.1.1` runs at the same time. The report gives Mbps, the added delay (`bloat_ms`) and RPM.

On Linux, the report also records `net.ipv4.tcp_ecn` and `net.core.default_qdisc`.

`diff` compares downlink, uplink, upload bufferbloat and idle gateway ping for each interface, and router DNS. It marks a gain of 1.5x or more in bold.

</details>

<details>
<summary><b>macOS</b></summary>

- By default, the test uses the default-route interface. Pings bind to the interface. The load test does not.
- The RF stage saves the first part of `system_profiler SPAirPortDataType`. There is no channel scan.
- `networkQuality -v` adds the native RPM and L4S result.

</details>

<details>
<summary><b>Security</b></summary>

- A report has SSIDs, BSSIDs and IP addresses of your network and of nearby networks. Do not share it in public.
- A run sends traffic to `1.1.1.1`, `8.8.8.8` and `speed.cloudflare.com`. The load test can move up to 300 MB for each interface.
- It does not change network settings.

</details>

## Develop

```sh
python3 -m unittest discover tests
uv run --with playwright scripts/readme_media.py   # README media from sample data (needs Chromium, jq, ImageMagick, ffmpeg)
```

## License

MIT. The workflow is adapted from a diagnostic prompt by [@brunovolpato](https://x.com/brunovolpato/status/2124706069440057360).
