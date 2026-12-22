# StratAI

Switch between local [Strata](https://github.com/Niko1221/Strata) models from the Linux system tray or a GTK settings window. Open the full **Strata Web** app or [OpenCode Web](https://github.com/anomalyco/opencode) in separate WebKitGTK windows. No cloud account or model API key is required.

## Install

Use a normal desktop account on x86-64 Ubuntu or a derivative such as Linux Mint, with Python 3.10 or newer and WebKitGTK 4.1 available through apt. Install the appropriate GPU driver first. With access to this private repository:

```sh
git clone https://github.com/tsafago/StratAI.git
cd StratAI
./install.sh
```

Only missing apt dependencies require `sudo`. The installer verifies SHA-256 checksums for Strata Terminal v0.2.38, the matching Strata Linux release and OpenCode 2.6.7. It extracts the production npm app, Node and Strata's matched internal agent from the Linux release. No system Node, npm build or FUSE mount is needed. It adds **StratAI**, **Strata Web** and **OpenCode Web** to the application menu.

**Before choosing Install:** the default Strata endpoint is `0.0.0.0:8080` with **no API key**. Anyone who can reach it can use inference and any enabled tools, potentially including file access. For this computer only, set **Strata → IPv4 Address** to `127.0.0.1` and apply before setup. StratAI never opens firewall ports. An optional key uses the desktop Secret Service keyring; the local HTTP connection is not encrypted. Do not expose it to the public internet.

## Update

Choose **Quit StratAI** (not just close Settings). In your original clone, run:

```sh
git pull --ff-only
./install.sh
```

Reopen StratAI. Reinstalling refreshes the code, launchers and icons, reuses matching runtimes and keeps your sign-in choice, keyring, downloaded models, chats and projects. The old default Qwen4/Inkling list changes to Qwen4/Glimmer unless you chose Inkling at sign-in. Custom lists are retained. Click **Install** to download Glimmer; Inkling remains on disk and can be added back. The standalone DeepSeek launcher is removed. Its existing `dsh` and `workspaces` folders are preserved, not imported into the new apps.

## First run

Open **StratAI**. Both builds are selected. Review the download, preparation space and hardware estimate before confirming. The installer itself does not download weights.

| Model | Role | Approximate download |
| --- | --- | ---: |
| Qwen4-35B-A3B GSQ-RCO-Q4_K_S | Default at sign-in | 43.6 GB |
| Muse-Glimmer 1.5 30B GSQ-RCO-IQ2_XS | Smaller build with DFlash-2 where supported | 14.7 GB |

Allow about **85 GB** for a fresh setup including Qwen4 preparation and an engine reserve. Actual requirements depend on existing files and engine packages. Strata prepares non-startup models on loopback, unloading each before the next one. The progress bar shows measured transfers, including resumed chunks, and pulses during work without a known total. **Details** or **Show Activity** in the tray displays recent steps. Closing it does not cancel the operation. If setup stops, reopen StratAI and review again. Signing in never authorizes missing downloads.

Strata selects hardware automatically. **Strata → Graphics** lists the available devices and supported same-vendor groups. On AMD, check HIP compatibility and read/write access to `/dev/kfd` and the render device. On NVIDIA, check `nvidia-smi` and CUDA driver compatibility. StratAI does not install drivers or assign fixed GPU layers.

A 16 GiB card such as the RX 6950 XT or RTX A4000 may share Qwen4 with system RAM. The [RX 6950 XT report](https://www.stratat.com/en/issues/10466) is a Windows result, not a Linux speed or fit guarantee. Glimmer's smaller footprint doesn't guarantee higher throughput. If memory is tight, reduce the context or select a smaller build. StratAI will not silently substitute another model.

## Use

- **Models:** select a model to switch. Switching interrupts active requests. The check mark appears only after Strata reports the requested model loaded. Removing a menu entry leaves files on disk. **Unload Active Model** keeps StratAI running; **Quit** stops its own services.
- **Model Settings:** click the gear beside a build. The context defaults to **256K (262,144 tokens)** or the largest supported size below it. Set a default thinking level where Terminal supports it. Applying changes to a running model restarts it. A context window covers the whole conversation, not the maximum length of one reply.
- **Startup:** enabled at graphical sign-in, not before login. Pick a model or **None** to start only the tray. Closing settings keeps the tray active. Without an indicator host, use the window and application launcher instead. On GNOME, enable the Ubuntu AppIndicators or AppIndicator and KStatusNotifierItem Support extension.
- **Optimize Active Model:** interrupts service to compare the baseline and candidate launch options on loopback using Strata's `serving-smoke` suite. **Details** shows the candidate, warm-up, rounds and measurements. The median throughput gain must exceed 5% and observed variation, with no more than 10% worse first-token latency in either workload and no reported VRAM saturation. The baseline is restored before you decide. Apply or reset results per model, hardware, context and thinking setting.

## Chat and projects

Launch either web app from Models, the tray or the application menu. Choose a model if none is loaded. Both interfaces run on loopback only, on demand. Use **StratAI** to install, switch and unload models. Switching reopens any open web windows against the new model. Review tool permissions before granting access to files or commands.

**Strata Web** uses the full project and chat interface, not the model server's basic page. Select a folder for a project. The composer offers per-chat reasoning options for the selected family, including Qwen3.8. Qwen4 offers Off, Low, High and X-High; Glimmer offers Low, Medium, High and X-High. Strata's internal agent handles tools and automatic compaction. **Settings → Tools → Search the web** defaults to built-in DuckDuckGo without a key. Search queries leave your computer. The initial Ask first mode still requests permission, and disabling search persists.

**OpenCode Web** uses a separate local workspace and profile with the current model, automatic compaction and a reply budget based on the running context and output limit. The web login is paired automatically and is separate from any model API key.

**Vision** appears beside the active model only when its running engine reports image support. Both apps then accept image attachments. Support depends on the build, picture reader and backend; downloading a vision file alone does not mean the engine can use it.

## Remove

Quit StratAI. If you set a key, turn off **Require API Key** and apply before quitting. Remove the desktop entries:

```sh
data="${XDG_DATA_HOME:-$HOME/.local/share}"
config="${XDG_CONFIG_HOME:-$HOME/.config}"
for id in io.github.tsafago.StratAI io.github.tsafago.StratAI.Strata io.github.tsafago.StratAI.OpenCode; do
    rm -f "$data/applications/$id.desktop" "$data/icons/hicolor/scalable/apps/$id.svg"
done
rm -f "$config/autostart/io.github.tsafago.StratAI.desktop"
gtk-update-icon-cache --force --ignore-theme-index "$data/icons/hicolor"
```

Back up `strata-web`, `opencode` and any older `dsh` and `workspaces` folders under `$data/stratai` first. Removing the `stratai` folders under `$data` and `$config` deletes the program, runtimes, local workspaces, conversations and settings. Strata's separate model directory (shown during setup) and shared system packages are retained.

## Development

Run `python3 -m unittest discover -s tests` on Linux. After installing, `STRATAI_SMOKE=1 dbus-run-session -- xvfb-run -a python3 -m unittest discover -s tests` also exercises the pinned planner, download parser, GTK pages, benchmark CLI, Strata Web agent and OpenCode against local fixtures. This needs `dbus-run-session`, Xvfb and xauth. No test downloads weights or measures GPU inference.
