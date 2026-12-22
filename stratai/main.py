"""StratAI desktop application."""

from collections import deque
import ctypes
import json
import os
import signal
import sys
import threading
from urllib.parse import urlsplit

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Handy", "1")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as Indicator, Gdk, Gio, GLib, Gtk, Handy, Pango

import benchmark
from desktop import APP_ID, QWEN, ROOT, WEB_APPS, save, secret, settings, validate_key
from engine import Controller, check_port, estimate, require_space, space


STYLE = b"""
.settings-pane { background: shade(@theme_bg_color, 0.965); }
.settings-pane list, .settings-pane headerbar, .page-header {
    background: transparent; border: none; box-shadow: none;
}
.settings-pane row { border-radius: 9px; margin: 2px 10px; padding: 0 12px; min-height: 42px; }
.settings-pane row:selected { background: alpha(@theme_fg_color, 0.10); color: @theme_fg_color; }
.settings-pane row:not(:selected):hover { background: alpha(@theme_fg_color, 0.06); }
.settings-pane row:selected label, .settings-pane row:selected image { color: @theme_fg_color; }
.settings-group {
    background: @theme_base_color; border-radius: 12px;
    box-shadow: 0 1px 3px alpha(black, 0.11), 0 0 0 1px alpha(@theme_fg_color, 0.07);
}
.settings-group row { min-height: 54px; padding: 0 14px; border-bottom: 1px solid alpha(@theme_fg_color, 0.1); }
.settings-group row:first-child { border-top-left-radius: 12px; border-top-right-radius: 12px; }
.settings-group row:last-child { border-bottom: none; border-bottom-left-radius: 12px; border-bottom-right-radius: 12px; }
.settings-group row.activatable:hover { background: alpha(@theme_fg_color, 0.045); }
.settings-group .model { min-height: 68px; }
.settings-group button:not(.flat), .settings-group entry, .settings-group spinbutton, .primary {
    border-radius: 8px;
}
.settings-group button.action { min-width: 60px; }
.group-title { font-weight: bold; margin: 0 0 3px 1px; }
.detail { font-size: 0.93em; color: alpha(@theme_fg_color, 0.76); }
.primary { font-weight: bold; padding: 5px 20px; }
.active-marker { color: @theme_selected_bg_color; }
"""


def style(widget, *classes):
    for name in classes:
        widget.get_style_context().add_class(name)
    return widget


def icon(name):
    return Gtk.Image.new_from_icon_name(name + "-symbolic", Gtk.IconSize.BUTTON)


def tool(name, title, action):
    widget = style(button("", action), "flat")
    widget.set_image(icon(name))
    widget.set_always_show_image(True)
    widget.set_tooltip_text(title)
    widget.get_accessible().set_name(title)
    return widget


def label(text):
    widget = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=60)
    widget.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    return widget


def box(*widgets, vertical=False, margin=0, spacing=10):
    row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                  spacing=spacing, margin=margin)
    for widget in widgets:
        row.add(widget)
    return row


def button(title, action):
    widget = Gtk.Button.new_with_mnemonic(title)
    widget.set_valign(Gtk.Align.CENTER)
    widget.connect("clicked", lambda *_: action())
    return widget


def combo(items, value):
    widget = Gtk.ComboBoxText(valign=Gtk.Align.CENTER)
    widget.get_cells()[0].set_property("ellipsize", Pango.EllipsizeMode.END)
    widget.get_cells()[0].set_property("width-chars", 23)
    for key, title in items.items():
        widget.append(key, title)
    widget.set_active_id(value)
    return widget


def row(title, widget=None, *, subtitle="", prefix=None, action=None):
    item = Handy.ActionRow(title=GLib.markup_escape_text(title), activatable=bool(action))
    if subtitle:
        item.set_subtitle(GLib.markup_escape_text(subtitle))
    if prefix:
        item.add_prefix(prefix)
    if widget:
        widget.set_valign(Gtk.Align.CENTER)
        widget.get_accessible().set_name(title)
        item.add(widget)
        if isinstance(widget, (Gtk.Switch, Gtk.CheckButton)):
            item.set_activatable_widget(widget)
    if action:
        item.connect("activated", lambda *_: action())
    return item


def group(title, *rows):
    items = style(Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE), "settings-group")
    for item in rows:
        items.add(item)
    if not title:
        return items
    return box(style(label(title), "group-title"), items, vertical=True, spacing=8)


def page(*widgets):
    content = box(*widgets, vertical=True, spacing=20)
    content.set_margin_start(32)
    content.set_margin_end(32)
    content.set_margin_top(18)
    content.set_margin_bottom(28)
    clamp = Handy.Clamp(maximum_size=680, tightening_threshold=560)
    clamp.add(content)
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
    scroll.add(clamp)
    return scroll


def primary(title, action):
    widget = style(button(title, action), "suggested-action", "primary")
    widget.set_halign(Gtk.Align.END)
    return widget


def identify(window, identity):
    window.set_icon_name(identity)
    window.set_wmclass(identity, identity)

    def mapped(widget):
        surface = widget.get_window()
        if surface.__gtype__.name == "GdkWaylandWindow":
            # GTK 3 does not expose its Wayland per-toplevel app ID setter through GI.
            pointer = ctypes.pythonapi.PyCapsule_GetPointer
            pointer.argtypes = (ctypes.py_object, ctypes.c_char_p)
            pointer.restype = ctypes.c_void_p
            setter = ctypes.CDLL("libgdk-3.so.0").gdk_wayland_window_set_application_id
            setter.argtypes = (ctypes.c_void_p, ctypes.c_char_p)
            setter.restype = None
            setter(pointer(surface.__gpointer__, None), identity.encode())

    window.connect_after("map", mapped)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.busy = self.closing = self.tray = False
        self.polling = False
        self.after_poll = None
        self.web = {}
        self.pending = []
        self.switching = False
        self.controller = None
        self.history = deque(maxlen=64)
        self.pulse_id = None
        self.plans = {}
        self.selected = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Handy.init()
        provider = Gtk.CssProvider()
        provider.load_from_data(STYLE)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.hold()
        self.window = Handy.ApplicationWindow(application=self, title="StratAI", default_width=852, default_height=590)
        self.window.set_size_request(720, 410)
        identify(self.window, APP_ID)
        self.window.connect("delete-event", self.close_settings)
        self.pages = Gtk.Notebook(vexpand=True, hexpand=True, show_tabs=False, show_border=False)
        self.header = style(Handy.HeaderBar(title="Models", has_subtitle=False, show_close_button=True,
                                             centering_policy=Handy.CenteringPolicy.STRICT), "page-header")
        self.refresh = tool("view-refresh", "Refresh hardware and models", self.retry)
        self.header.pack_start(self.refresh)
        self.nav = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, vexpand=True)
        titles = ["Models", "Startup", "Strata"]
        for title, image in zip(titles, ("drive-harddisk", "system-run", "network-server")):
            self.nav.add(box(icon(image), Gtk.Label(label=title), spacing=12))

        def navigate(_, selected):
            if selected:
                self.pages.set_current_page(selected.get_index())
                self.header.set_title(titles[selected.get_index()])
                self.refresh.set_visible(selected.get_index() == 0)

        self.nav.connect("row-selected", navigate)
        self.nav.select_row(self.nav.get_row_at_index(0))
        quit_button = style(Gtk.Button(), "flat")
        quit_button.connect("clicked", self.finish)
        quit_button.add(box(icon("system-shutdown"), Gtk.Label(label="Quit StratAI"), spacing=12, margin=5))
        side = style(box(Handy.HeaderBar(title="StratAI", has_subtitle=False), self.nav,
                         box(quit_button, margin=10), vertical=True, spacing=8), "settings-pane")
        side.set_size_request(194, -1)
        self.message = label("")
        self.message.set_hexpand(True)
        self.progress = Gtk.ProgressBar()
        self.progress.set_no_show_all(True)
        self.details = button("_Details", self.show_details)
        self.details.set_no_show_all(True)
        self.activity = Handy.Window(title="Activity", transient_for=self.window, default_width=470, default_height=340)
        identify(self.activity, APP_ID)
        self.activity.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        self.activity.connect("delete-event", lambda w, _: w.hide_on_delete())
        self.log = label("")
        self.log.set_yalign(0)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scroll.add(box(self.log, vertical=True, margin=20))
        self.activity.add(box(Handy.HeaderBar(title="Activity", show_close_button=True, has_subtitle=False),
                              scroll, vertical=True, spacing=0))
        self.cancel = button("_Cancel", self.interrupt)
        self.cancel.set_no_show_all(True)
        self.footer = box(box(self.message, self.progress, vertical=True, spacing=6),
                          self.details, self.cancel, margin=16)
        self.footer.show_all()
        self.footer.hide()
        self.footer.set_no_show_all(True)
        self.message.connect("notify::label", lambda w, _: self.footer.set_visible(bool(w.get_text())))
        self.tray_help = style(label("No tray detected. Enable AppIndicator support to run in the background."), "detail")
        self.tray_help.set_margin_start(24)
        self.tray_help.set_margin_bottom(14)
        self.tray_help.set_no_show_all(True)
        main = box(self.header, self.pages, self.footer, self.tray_help, vertical=True, spacing=0)
        self.window.add(box(side, Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), main, spacing=0))
        self.indicator = Indicator.Indicator.new(APP_ID, APP_ID, Indicator.IndicatorCategory.APPLICATION_STATUS)
        self.indicator.set_status(Indicator.IndicatorStatus.ACTIVE)
        Gio.bus_watch_name(Gio.BusType.SESSION, "org.kde.StatusNotifierWatcher",
                           Gio.BusNameWatcherFlags.NONE, self.tray_found, self.tray_missing)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.finish)
        GLib.timeout_add_seconds(10, self.monitor)

    def tray_found(self, *_):
        self.tray = True
        self.tray_help.hide()

    def tray_missing(self, *_):
        self.tray = False
        self.tray_help.show()
        if self.controller and not self.web and not self.pending:
            self.present()

    def do_command_line(self, cmd):
        args = cmd.get_arguments()[1:]
        login = "--login" in args
        mode = next((name for name in WEB_APPS if "--" + name in args), None)
        if self.controller:
            if mode:
                self.open_web(mode)
            elif not login:
                self.present()
            return 0
        try:
            self.cfg = settings()
            self.controller = Controller(self.cfg, self.notify)
        except (OSError, ValueError, RuntimeError) as error:
            self.present()
            self.message.set_text(str(error))
            return 1
        if mode:
            self.pending.append(mode)
        if not self.cfg["setup"] or (not login and not self.pending):
            self.present()
        self.submit("Checking hardware and models...", lambda: self.start(login), self.started)
        return 0

    def start(self, login):
        c = self.controller
        c.probe()
        c.reconcile()
        if not self.cfg["setup"]:
            for name in self.cfg["models"]:
                self.plans[name] = c.plan(name, self.cfg)
        elif login and not c.active and self.cfg["startup"] and self.cfg["initial"]:
            c.load(self.cfg["initial"])

    def started(self, _):
        if (not self.tray and not self.pending) or not self.cfg["setup"]:
            self.present()
        if self.pending and self.cfg["setup"]:
            self.open_web(self.pending[0])

    def present(self, *_):
        self.window.show_all()
        self.refresh.set_visible(self.pages.get_current_page() <= 0)
        self.window.present()

    def close_settings(self, *_):
        if self.tray or self.web:
            self.window.hide()
        else:
            self.finish()
        return True

    def finish(self, *_):
        if self.closing:
            return False
        self.closing = True
        if self.busy:
            self.interrupt()
        else:
            self.shutdown_owned()
        return False

    def shutdown_owned(self):
        self.activity.destroy()
        self.close_web()
        if self.controller:
            self.submit("Stopping StratAI...", self.controller.stop, lambda _: self.quit(), cancellable=False)
        else:
            self.quit()

    def interrupt(self):
        self.controller.cancel.set()
        self.cancel.set_sensitive(False)
        self.message.set_text("Cancelling...")

    def show_details(self):
        self.present()
        self.activity.show_all()
        self.activity.present()

    def notify(self, text, percent=None):
        GLib.idle_add(self.report, text, percent)

    def report(self, text, percent=None):
        if self.controller.cancel.is_set() and not self.closing:
            return
        if self.measured and percent is None:
            self.progress.set_fraction(0)
        if percent is not None:
            self.progress.set_fraction(percent / 100)
            text += f"  ·  {percent:.0f}%"
        self.measured = percent is not None
        self.message.set_text(text)
        if self.history and (self.history[0] == text or
                             (self.measured and self.history[0].split(" · ")[0] == text.split(" · ")[0])):
            self.history.popleft()
        self.history.appendleft(text)
        self.log.set_text("\n\n".join(self.history))

    def pulse(self):
        if not self.measured:
            self.progress.pulse()
        return True

    def submit(self, text, work, done=None, *, cancellable=True, quiet=False):
        if self.polling:
            self.after_poll = lambda: self.submit(text, work, done, cancellable=cancellable)
            return
        if self.busy:
            self.present()
            return
        self.busy = True
        self.polling = quiet
        self.controller.cancel.clear()
        if not quiet:
            self.history.clear()
            self.measured = False
            self.report(text)
            if not self.cfg["setup"] and hasattr(self, "setup_button"):
                self.setup_button.hide()
            self.details.set_visible(cancellable)
            self.progress.show()
            self.pulse_id = GLib.timeout_add(100, self.pulse)
            self.pages.set_sensitive(False)
            self.refresh.set_sensitive(False)
            self.cancel.set_sensitive(True)
            self.cancel.set_visible(cancellable)
            self.menu()

        def complete(result, error):
            self.busy = self.polling = False
            after_poll, self.after_poll = self.after_poll, None
            if not quiet:
                GLib.source_remove(self.pulse_id)
                self.progress.hide()
                self.details.hide()
                self.cancel.hide()
                self.activity.hide()
            if self.closing and cancellable:
                self.shutdown_owned()
                return
            if not quiet or error:
                self.pages.set_sensitive(True)
                self.refresh.set_sensitive(True)
                self.render()
            if error:
                self.closing = False
                self.pending.clear()
                self.message.set_text(str(error) or type(error).__name__)
                self.present()
            elif done:
                done(result)
            elif after_poll:
                after_poll()
            if not self.busy and not self.closing:
                if self.pending and self.cfg["setup"] and self.controller.active:
                    self.open_web(self.pending[0])
                else:
                    for mode, service in self.controller.services.items():
                        if mode not in self.web and service.process:
                            self.submit("Closing " + WEB_APPS[mode][0] + "...", service.stop)
                            break

        def job():
            try:
                result = work()
            except Exception as exc:
                GLib.idle_add(complete, None, exc)
            else:
                GLib.idle_add(complete, result, None)

        threading.Thread(target=job, daemon=True).start()

    def monitor(self):
        c = self.controller
        if c and not self.busy and c.active:
            def poll():
                try:
                    c.reconcile()
                except Exception:
                    c.active = None
                    for service in c.services.values():
                        service.stop()
                    raise
                for mode, service in c.services.items():
                    if service.process and service.process.poll() is not None:
                        service.stop()
                        raise RuntimeError(WEB_APPS[mode][0] + " stopped. Open it again to retry.")
            self.submit("", poll, quiet=True)
        return True

    def title(self, name):
        return self.controller.info.get("models", {}).get(name, {}).get("label", name)

    def menu(self):
        c = self.controller
        menu = Gtk.Menu()

        def add(title, action, enabled=True):
            item = Gtk.MenuItem.new_with_label(title)
            item.set_sensitive(enabled)
            item.connect("activate", lambda *_: action())
            menu.append(item)

        for name in self.cfg["models"]:
            item = Gtk.CheckMenuItem.new_with_label(self.title(name))
            item.set_active(c.active == name)
            item.set_sensitive(not self.busy and c.active != name)
            item.connect("activate", lambda _, n=name: self.select(n))
            menu.append(item)
        menu.append(Gtk.SeparatorMenuItem())
        add("Unload Active Model", self.unload, not self.busy and bool(c.active))
        for mode, (title, _) in WEB_APPS.items():
            add("Open " + title, lambda m=mode: self.open_web(m), not self.busy)
        if self.busy and not self.polling and not self.closing:
            add("Show Activity", self.show_details)
        add("Settings", self.present)
        add("Quit", self.finish)
        menu.show_all()
        self.indicator.set_menu(menu)
        self.tray_menu = menu

    def render(self):
        c = self.controller
        if not c.active:
            self.close_web()
        else:
            for mode, window in list(self.web.items()):
                if not c.services[mode].process:
                    window.destroy()
        self.menu()
        if not c.info:
            if not self.pages.get_n_pages():
                self.pages.append_page(box(button("_Retry", self.retry), margin=20), Gtk.Label(label="Models"))
                self.pages.show_all()
            return
        selected = self.nav.get_selected_row()
        index = selected.get_index() if selected else 0
        while self.pages.get_n_pages():
            self.pages.remove_page(0)
        self.pages.append_page(self.models_page(), Gtk.Label(label="Models"))
        self.pages.append_page(self.startup_page(), Gtk.Label(label="Startup"))
        self.pages.append_page(self.server_page(), Gtk.Label(label="Strata"))
        self.pages.show_all()
        self.pages.set_current_page(index)
        self.message.set_text("")

    def retry(self):
        self.submit("Checking hardware...", lambda: self.start(False), self.started)

    def hardware(self):
        info = self.controller.info
        names = []
        for g in info["cards"]:
            name = f"{g['name']} ({g.get('vram_gb', '?')} GiB"
            if g.get("free") is not None:
                name += f", {g['free']} free"
            names.append(name + ")" + (": " + g["problem"] if g.get("problem") else ""))
        if not info["devices"]:
            names.append("No usable GPU detected. Check the GPU driver and device permissions.")
        available = f" ({info['available']} available)" if info["available"] is not None else ""
        names.append(f"{info['ram']} GiB RAM" + available)
        return "\n".join(names)

    def setup_summary(self):
        c = self.controller
        selected = [n for n, check in self.checks.items() if check.get_active()]
        self.selected = set(selected)
        lines = []
        if selected and all(n in self.plans for n in selected):
            try:
                disks = space([(c.model(n), self.plans[n]) for n in selected])
            except (OSError, RuntimeError) as error:
                self.summary.set_text(str(error))
                self.setup_button.set_sensitive(False)
                return
            for d in disks:
                need = d["download"] + d["prepare"] + d["engine"]
                lines.append(f"{need:.1f} GB needed including preparation. {d['free']:.1f} GB available.")
        if QWEN in selected:
            device = self.cfg["device"]
            context, _ = c.inference(QWEN, self.cfg)
            fits = [fit[str(context)] for key, fit in c.info["fit"].items() if key == device or (
                    device == "auto" and key.startswith(str(c.info["vendor"]) + ":"))]
            if fits:
                _, ram, mode = min(fits, key=lambda f: f[1])
                if mode == "hybrid":
                    lines.append(f"Qwen4 will share GPU and system memory. Allow {ram:.1f} GiB of RAM.")
                elif mode == "drive":
                    lines.append("Qwen4 may need SSD streaming. Try a shorter context or a smaller model.")
        self.summary.set_text("\n".join(lines))
        self.setup_button.set_sensitive(bool(selected))

    def exposure(self):
        cfg = self.cfg
        if cfg["host"].startswith("127."):
            return "Only this computer can connect."
        access = "Clients with the API key" if cfg["key"] else "Anyone who can reach this address"
        return (f"{access} can use the model and tools that read or change files at "
                f"{cfg['host']}:{cfg['port']}. For local access only, set the address to 127.0.0.1 in Strata.")

    def model_row(self, name, controls, prefix=None):
        build = self.controller.info["models"].get(name, {}).get("build", "")
        title = self.title(name).removesuffix(" " + build)
        if build:
            context, effort = self.controller.inference(name, self.cfg)
            build += f"  ·  {context // 1024}K"
            if effort:
                build += "  ·  Thinking: " + self.effort_label(effort)
            controls = box(controls, tool("emblem-system", "Model settings", lambda: self.configure(name)), spacing=4)
        if name == self.controller.active:
            build += "  ·  Running"
            if self.controller.health.get("images") is True:
                build += "  ·  Vision"
            prefix = style(icon("object-select"), "active-marker")
        return style(row(title, controls, subtitle=build, prefix=prefix), "model")

    @staticmethod
    def effort_label(value):
        return "X-High" if value == "xhigh" else value.title()

    def configure(self, name):
        c = self.controller
        model = c.model(name)
        current, effort = c.inference(name, self.cfg)
        active = name == c.active
        dialog = Gtk.Dialog(title="Model Settings", transient_for=self.window, modal=True, use_header_bar=True)
        identify(dialog, APP_ID)
        dialog.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Restart Model" if active else "_Apply",
                           Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        context = combo({str(n): f"{n // 1024}K ({n:,} tokens)" for n in model["contexts"]}, str(current))
        rows = [row("Context Window", context)]
        if model["efforts"]:
            thinking = combo({"default": "Model default", **{e: self.effort_label(e) for e in model["efforts"]}},
                             effort or "default")
            rows.append(row("Thinking", thinking))
        note = "Larger contexts use more memory."
        if active:
            note += " Restarting stops active requests."
        dialog.get_content_area().add(box(group(self.title(name), *rows), style(label(note), "detail"),
                                          vertical=True, margin=22, spacing=12))
        dialog.show_all()
        response = dialog.run()
        size = int(context.get_active_id())
        level = thinking.get_active_id() if model["efforts"] else "default"
        dialog.destroy()
        chosen = dict(context=size, effort=None if level == "default" else level)
        if response != Gtk.ResponseType.OK or (size, chosen["effort"]) == (current, effort):
            return
        updated = dict(self.cfg, inference={**self.cfg["inference"], name: chosen})

        def apply():
            plan = c.plan(name, updated)
            try:
                if active:
                    c.load(name, cfg=updated)
                save(updated)
            except Exception:
                if active:
                    c.cancel.clear()
                    c.load(name)
                raise
            self.cfg.update(updated)
            self.plans[name] = plan

        if active:
            self.close_web(reopen=True)
        self.submit("Checking model settings...", apply, lambda _: self.message.set_text("Model settings saved."))

    def models_page(self):
        c = self.controller
        if not self.cfg["setup"]:
            self.checks = {}
            if self.selected is None:
                self.selected = set(self.cfg["models"])
            rows = []
            for name in self.cfg["models"]:
                gb = self.plans.get(name, {}).get("download", {}).get("gb")
                check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
                check.get_accessible().set_name(self.title(name))
                check.set_active(name in self.selected)
                check.connect("toggled", lambda *_: self.setup_summary())
                self.checks[name] = check
                item = self.model_row(name, style(label(f"{gb:.1f} GB" if gb is not None else ""), "detail"), check)
                item.set_activatable_widget(check)
                rows.append(item)
            self.summary = style(label(""), "detail")
            self.setup_button = primary("_Review Setup…", self.review_setup)
            self.setup_summary()
            storage = row("Model folder", subtitle=c.info["data"], prefix=icon("folder"))
            hardware = row("Hardware", subtitle=self.hardware(), prefix=icon("computer"))
            return page(group("Models to Install", *rows),
                        box(group("", storage, hardware), self.summary, vertical=True),
                        box(icon("network-wired"), style(label(self.exposure()), "detail")), self.setup_button)
        rows = []
        actions = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for name in self.cfg["models"]:
            active = c.active == name
            ready = c.info["models"].get(name, {}).get("installed")
            action = style(button("Unload" if active else ("Load" if ready else "Install…"),
                                  self.unload if active else lambda n=name: self.select(n)), "action")
            actions.add_widget(action)
            remove = tool("user-trash", "Remove from list", lambda n=name: self.remove(n))
            remove.set_sensitive(not active)
            rows.append(self.model_row(name, box(action, remove, spacing=6), Gtk.Box(width_request=16)))
        rows.append(row("Add Model…", prefix=icon("list-add"), action=self.add_model))
        if c.record and not c.active:
            rows.append(row("Stop Previous Launch", prefix=icon("media-playback-stop"), action=self.unload))
        tuned = bool(c.active and c.fingerprint(c.active) in self.cfg["tuning"])
        tune = row("Reset Optimization…" if tuned else "Optimize Active Model…", icon("go-next"),
                   prefix=icon("preferences-system"), action=self.reset if tuned else self.optimize)
        tune.set_sensitive(bool(c.active))
        web = [row("Open " + title, icon("window-new"), prefix=Gtk.Image.new_from_icon_name(identity, Gtk.IconSize.LARGE_TOOLBAR),
                   action=lambda m=mode: self.open_web(m)) for mode, (title, identity) in WEB_APPS.items()]
        return page(group("Local Models", *rows), group("Tools", *web, tune))

    def startup_page(self):
        enabled = Gtk.Switch(active=self.cfg["startup"])
        initial = combo({"none": "None", **{n: self.title(n) for n in self.cfg["models"]}},
                        self.cfg["initial"] or "none")

        def update(*_):
            chosen = initial.get_active_id()
            self.persist(startup=enabled.get_active(), initial=None if chosen == "none" else chosen)

        enabled.connect("notify::active", update)
        initial.connect("changed", update)
        pick = row("Load Model", initial)
        pick.set_sensitive(enabled.get_active())
        return page(group("At Sign-In", row("Start StratAI", enabled), pick))

    def server_page(self):
        host = Gtk.Entry(text=self.cfg["host"], width_chars=18)
        port = Gtk.SpinButton.new_with_range(1, 65535, 1)
        port.set_value(self.cfg["port"])
        auth = Gtk.Switch(active=self.cfg["key"])
        key = Gtk.Entry(visibility=False, width_chars=24)
        key.set_placeholder_text("Keep saved key" if self.cfg["key"] else "Stored in keyring")
        key_row = row("API Key", key)
        key_row.show_all()
        key_row.set_no_show_all(True)
        key_row.set_visible(self.cfg["key"])
        auth.connect("notify::active", lambda w, _: key_row.set_visible(w.get_active()))
        gpu = combo({"auto": "Automatic", **self.controller.info["devices"]}, self.cfg["device"])

        def update():
            new = dict(self.cfg, port=port.get_value_as_int(), host=host.get_text().strip(),
                       device=gpu.get_active_id(), key=auth.get_active())
            value = key.get_text()
            if not new["device"]:
                self.message.set_text("Choose an available device.")
                return
            if self.controller.record and not self.ask("Unload the current model to change settings?",
                                                       "Active requests will stop. Load a model again to resume.", "Unload and apply"):
                return

            def change():
                c = self.controller
                check_port(new, c.record)
                if new["key"]:
                    if value:
                        validate_key(value)
                    elif not self.cfg["key"]:
                        raise ValueError("Enter an API key first.")
                    else:
                        secret("lookup")
                c.stop()
                if new["key"] and value:
                    secret("store", value)
                elif not new["key"] and self.cfg["key"]:
                    secret("clear")
                c.key = ""
                save(new)
                self.cfg.update(new)
                self.plans.clear()
                if not new["setup"]:
                    self.start(False)

            self.close_web()
            self.submit("Applying settings...", change, lambda _: self.message.set_text("Settings saved."))

        return page(group("Server", row("IPv4 Address", host), row("Port", port),
                          row("Require API Key", auth), key_row),
                    box(group("Hardware", row("Graphics", gpu)), style(label(self.hardware()), "detail"), vertical=True),
                    primary("_Apply", update))

    def persist(self, **changes):
        try:
            save({**self.cfg, **changes})
        except OSError as exc:
            self.message.set_text(str(exc))
            return
        self.cfg.update(changes)
        self.render()
        self.message.set_text("Settings saved.")

    def ask(self, title, detail, action):
        self.present()
        dialog = Gtk.MessageDialog(transient_for=self.window, modal=True, text=title,
                                   message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.CANCEL)
        dialog.format_secondary_text(detail)
        dialog.add_button(action, Gtk.ResponseType.OK)
        answer = dialog.run()
        dialog.destroy()
        return answer == Gtk.ResponseType.OK

    def review_setup(self):
        c = self.controller
        names = [n for n, check in self.checks.items() if check.get_active()]

        def review():
            check_port(self.cfg)
            plans = [(c.model(n), c.plan(n, self.cfg)) for n in names]
            disks = space(plans)
            require_space(disks)
            warnings = dict.fromkeys(w for _, p in plans for w in p["warnings"] if not w.startswith("No API key"))
            paths = dict.fromkeys(m["path"] for m, _ in plans)
            initial = self.cfg["initial"]
            load = "Load " + self.title(initial) if initial in names else "Leave models unloaded"
            return "\n".join([*(self.title(n) for n in names), *paths, estimate(disks), *warnings,
                              load + " after setup.", self.exposure()])

        def confirm(detail):
            if self.ask("Install selected models?", detail, "Install"):
                if self.cfg["initial"] not in names:
                    self.cfg["initial"] = None

                def install():
                    c.setup(names)
                    save({**self.cfg, "models": names, "setup": True})
                    self.cfg.update(models=names, setup=True)

                self.submit("Preparing models...", install)

        self.submit("Checking storage and model fit...", review, confirm)

    def add_model(self):
        choices = {k: v["label"] for k, v in self.controller.info["models"].items() if k not in self.cfg["models"]}
        if not choices:
            self.message.set_text("All catalog models are listed.")
            return
        dialog = Gtk.Dialog(title="Add model", transient_for=self.window, modal=True)
        dialog.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Add", Gtk.ResponseType.OK)
        pick = combo(choices, next(iter(choices)))
        dialog.get_content_area().add(box(pick, margin=16))
        dialog.show_all()
        if dialog.run() == Gtk.ResponseType.OK:
            self.persist(models=[*self.cfg["models"], pick.get_active_id()])
        dialog.destroy()

    def remove(self, name):
        if self.ask("Remove " + self.title(name) + "?", "Downloaded files stay on disk.", "Remove"):
            self.persist(models=[n for n in self.cfg["models"] if n != name],
                         initial=None if self.cfg["initial"] == name else self.cfg["initial"])

    def select(self, name):
        c = self.controller
        if not self.cfg["setup"] or not c.info:
            self.menu()
            self.present()
            return

        def review():
            plan = c.plan(name, self.cfg)
            disks = space([(c.model(name), plan)])
            require_space(disks)
            if plan["download"]["gb"] or not plan["download"]["engine_usable"]:
                return "\n".join([c.model(name)["path"], estimate(disks), *plan["warnings"]])
            return ""

        def confirm(detail):
            download = bool(detail)
            if c.active:
                detail += "\nSwitching stops active requests to " + self.title(c.active) + "."
            if not detail or self.ask("Load " + self.title(name) + "?", detail.strip(), "Load"):
                self.close_web(reopen=True)
                self.submit("Loading...", lambda: c.load(name, approved=download))

        self.submit("Checking model...", review, confirm)

    def unload(self):
        self.pending.clear()
        self.close_web()
        self.submit("Unloading...", self.controller.stop)

    def optimize(self):
        if self.ask("Compare local performance?", "Active requests will stop. StratAI will restart the model "
                    "on loopback for repeated benchmarks, then restore your baseline.", "Run benchmarks"):
            self.close_web()
            self.submit("Benchmarking...", lambda: benchmark.compare(self.controller), self.results)

    def results(self, result):
        lines, choice = result
        if not choice:
            self.message.set_text("No reliable improvement.\n" + lines)
        elif self.ask("Apply " + benchmark.LABELS[choice] + "?", lines + "\nThe model will restart.", "Apply"):
            self.submit("Applying optimization...", lambda: benchmark.apply(self.controller, choice))

    def reset(self):
        if self.ask("Reset optimization?", "The model will restart with Strata defaults.", "Reset"):
            self.close_web(reopen=True)
            self.submit("Restoring defaults...", lambda: benchmark.apply(self.controller, None))

    def close_web(self, reopen=False):
        self.switching = True
        for mode, window in list(self.web.items()):
            if reopen and mode not in self.pending:
                self.pending.append(mode)
            window.destroy()
        self.switching = False

    def open_web(self, mode):
        if mode in self.web:
            self.web[mode].present()
            return
        if mode not in self.pending:
            self.pending.append(mode)
        if self.busy:
            return
        title = WEB_APPS[mode][0]
        if not self.controller.active:
            self.present()
            self.nav.select_row(self.nav.get_row_at_index(0))
            self.message.set_text("Load a model to open " + title + ".")
        else:
            self.pending.remove(mode)
            self.submit("Opening " + title + "...", lambda: self.controller.open_web(mode),
                        lambda url: self.show_web(mode, url))

    def show_web(self, mode, url):
        gi.require_version("WebKit2", "4.1")
        from gi.repository import WebKit2
        title, identity = WEB_APPS[mode]

        def policy(view, decision, kind):
            if kind not in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION, WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
                return False
            target = decision.get_navigation_action().get_request().get_uri()
            parsed = urlsplit(target)
            if parsed.scheme == "http" and parsed.netloc == urlsplit(url).netloc:
                return False
            decision.ignore()
            if parsed.scheme in ("http", "https"):
                Gtk.show_uri_on_window(window, target, Gtk.get_current_event_time())
            return True

        def closed(*_):
            self.web.pop(mode)
            if not self.tray and not self.closing and not self.web:
                self.present()
            service = self.controller.services[mode]
            if service.process and not self.busy and not self.closing and not self.switching:
                self.submit("Closing " + title + "...", service.stop)

        window = self.web[mode] = Handy.Window(title=title, default_width=1120, default_height=800)
        identify(window, identity)
        window.connect("destroy", closed)
        manager = WebKit2.UserContentManager()
        context = WebKit2.WebContext.new_ephemeral()
        if mode == "strata":
            data = ROOT / "web" / self.controller.active
            storage = WebKit2.WebsiteDataManager(base_data_directory=str(data), base_cache_directory=str(data / "cache"))
            context = WebKit2.WebContext.new_with_website_data_manager(storage)
            _, effort = self.controller.inference(self.controller.active, self.cfg)
            value = {"xhigh": "Max", "on": "High"}.get(effort, effort.title() if effort else None)
            script = """
                (() => {
                if (location.origin !== %s) return;
                const requested = %s;
                if (requested !== localStorage.getItem('stratai.effort')) {
                    const prefs = JSON.parse(localStorage.getItem('strata.prefs.v2') || '{}');
                    prefs.chatDefaults ??= {};
                    if (requested) prefs.chatDefaults.thinking = requested;
                    else delete prefs.chatDefaults.thinking;
                    localStorage.setItem('strata.prefs.v2', JSON.stringify(prefs));
                    if (requested) localStorage.setItem('stratai.effort', requested);
                    else localStorage.removeItem('stratai.effort');
                }
                })();
            """ % (json.dumps(url.rstrip("/")), json.dumps(value))
            manager.add_script(WebKit2.UserScript.new(script, WebKit2.UserContentInjectedFrames.TOP_FRAME,
                               WebKit2.UserScriptInjectionTime.START, None, None))
        view = WebKit2.WebView(web_context=context, user_content_manager=manager)
        view.connect("decide-policy", policy)
        view.set_vexpand(True)
        bar = Handy.HeaderBar(title=title, has_subtitle=False, show_close_button=True)
        window.add(box(bar, view, vertical=True, spacing=0))
        window.show_all()
        view.load_uri(url)
        window.present()


if __name__ == "__main__":
    os.umask(0o077)
    GLib.set_prgname(APP_ID)
    GLib.set_application_name("StratAI")
    sys.exit(App().run(sys.argv))
