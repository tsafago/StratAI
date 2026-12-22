# StratAI

Switch between local [Strata](https://github.com/Niko1221/Strata) models from the Linux system tray or a GTK settings window. Open [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) in a separate WebKitGTK window. No cloud account or model API key is required.

## Install

Use a normal desktop account on x86-64 Ubuntu or a derivative such as Linux Mint, with Python 3.10 or newer and WebKitGTK 4.1 available through apt. Install the appropriate GPU driver first. With access to this private repository:

```sh
git clone https://github.com/tsafago/StratAI.git
cd StratAI
./install.sh
```

Only missing apt dependencies require `sudo`. The installer verifies the Strata Terminal v0.2.38 archive, installs the locked Harness package locally and uses a compatible Node.js or downloads a verified private copy. It adds **StratAI** and **DeepSeek Harness** to the application menu. To update, quit StratAI, run `git pull --ff-only` and rerun `./install.sh`.

**Before choosing Install:** the default Strata endpoint is `0.0.0.0:8080` with **no API key**. Anyone who can reach it can use inference and any enabled tools, potentially including file access. For this computer only, set **Strata → IPv4 Address** to `127.0.0.1` and apply before setup. StratAI never opens firewall ports. An optional key uses the desktop Secret Service keyring; the local HTTP connection is not encrypted. Do not expose it to the public internet.

## First run

Open **StratAI**. Both builds are selected. Review the download, preparation space and hardware estimate before confirming. The installer itself does not download weights.

| Model | Role | Approximate download |
| --- | --- | ---: |
| Qwen4-35B-A3B GSQ-RCO-Q4_K_S | Default at sign-in | 43.6 GB |
| Inkling-2-Mini SQ-10 | Lighter alternative | 11.1 GB |

Allow about **81 GB** for a fresh setup including Qwen4 preparation and an engine reserve. Actual requirements depend on existing files and engine packages. Strata prepares non-startup models on loopback, unloading each before the next one. If setup stops, reopen StratAI and review again. A sign-in never authorizes missing downloads.

Strata selects hardware automatically. **Strata → Graphics** lists the available devices and supported same-vendor groups. On AMD, check HIP compatibility and read/write access to `/dev/kfd` and the render device. On NVIDIA, check `nvidia-smi` and CUDA driver compatibility. StratAI does not install drivers or assign fixed GPU layers.

A 16 GiB card such as the RX 6950 XT or RTX A4000 may share the 32K-context Qwen4 workload with system RAM. The [RX 6950 XT report](https://www.stratat.com/en/issues/10466) is a Windows result, not a Linux speed or fit guarantee. If the model cannot load, check available memory or select Inkling explicitly. StratAI will not silently substitute another build.

## Use

- **Models:** select a model to switch. Switching interrupts active requests. The check mark appears only after Strata reports the requested model loaded. Removing a menu entry leaves files on disk. **Unload Active Model** keeps StratAI running; **Quit** stops its own services.
- **Startup:** enabled at graphical sign-in, not before login. Pick a model or **None** to start only the tray. Closing settings keeps the tray active. Without an indicator host, use the window and application launcher instead. On GNOME, enable the Ubuntu AppIndicators or AppIndicator and KStatusNotifierItem Support extension.
- **DeepSeek Harness:** open from the tray, Models or the application menu. Choose a model if none is loaded. The web server is loopback-only and runs on demand. Its private browser session is separate from the model API key. Conversations and workspaces are stored locally. Review tool permissions before granting access to files or commands.
- **Optimize Active Model:** interrupts service to compare the baseline and candidate launch options on loopback using Strata's `serving-smoke` suite. Each gets a short answer check, warm-up and three rounds of serial and mixed prompts. The median throughput gain must exceed 5% and observed variation, with no more than 10% worse first-token latency in either workload and no reported VRAM saturation. The baseline is restored before you decide. Apply or reset results per model and hardware configuration.

## Remove

Quit StratAI. If you set a key, turn off **Require API Key** and apply before quitting. Remove the desktop entries:

```sh
data="${XDG_DATA_HOME:-$HOME/.local/share}"
config="${XDG_CONFIG_HOME:-$HOME/.config}"
rm -f "$data/applications/stratai.desktop" "$data/applications/stratai-harness.desktop" "$config/autostart/stratai.desktop"
```

Back up `dsh` and `workspaces` under `$data/stratai` if needed, then remove the `stratai` folders under `$data` and `$config` to delete the program, its runtimes, conversations and settings. Strata's separate model directory (shown during setup) and shared system packages are retained.

## Development

Run `python3 -m unittest discover -s tests` on Linux. After installing, `STRATAI_SMOKE=1 dbus-run-session -- xvfb-run -a python3 -m unittest discover -s tests` also exercises the real planner, GTK pages, benchmark CLI and keyless Harness streaming against a local HTTP fixture. This needs `dbus-run-session`, Xvfb and xauth. No test downloads weights or measures GPU inference.
