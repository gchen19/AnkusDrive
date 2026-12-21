"""The AnkusDrive workbench's commands and dialogs (FreeCAD GUI side).

Three commands:

* AnkusDrive_CheckSetup  - finds the ``ankusdrive`` program, shows the FreeCAD it will
  drive, and runs ``ankusdrive doctor`` against this FreeCAD; when AnkusDrive is not
  installed it shows the one install step.
* AnkusDrive_ConnectApp  - shows or writes the MCP config for Claude Desktop, Claude
  Code or Cursor, with absolute paths, pointed at this FreeCAD's freecadcmd, under a
  warning that the AI app acts with the user's permissions.
* AnkusDrive_OpenDocs    - opens the AnkusDrive website.

The logic lives in ankusdrive_wb_setup (no FreeCAD, no Qt) so it can be tested alone.
"""

import os

import FreeCAD
import FreeCADGui
from PySide import QtCore, QtGui

import ankusdrive_wb_setup as S

ICONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Resources", "icons")
DOCTOR_TIMEOUT_S = 180  # `ankusdrive doctor` starts FreeCAD; stop it if it hangs


def icon(name):
    return os.path.join(ICONS, name)


def _tr(text):
    return QtCore.QCoreApplication.translate("AnkusDrive", text)


def this_freecad():
    """(version text, freecadcmd or None, note about freecadcmd or None, supported)."""
    v = FreeCAD.Version()
    version = ".".join(v[:3])
    cmd, why = S.freecadcmd_for(FreeCAD.getHomePath())
    return version, cmd, why, S.freecad_supported(v)


def _mono(widget):
    font = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
    widget.setFont(font)
    return widget


def _copy(text):
    QtGui.QApplication.clipboard().setText(text)
    FreeCAD.Console.PrintMessage("AnkusDrive: copied to the clipboard\n")


def _main_window():
    return FreeCADGui.getMainWindow()


class _Facts(QtGui.QFormLayout):
    def add(self, label, value, ok=None):
        text = QtGui.QLabel(value)
        text.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        text.setWordWrap(True)
        if ok is not None:
            mark = "✓ " if ok else "✗ "
            text.setText(mark + value)
            text.setStyleSheet("color: #2E7D32;" if ok else "color: #C62828;")
        self.addRow(QtGui.QLabel(f"<b>{label}</b>"), text)


class CheckSetupDialog(QtGui.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AnkusDrive_CheckSetupDialog")
        self.setWindowTitle(_tr("AnkusDrive setup"))
        self.resize(760, 560)
        self.exe = S.find_executable()
        self.version, self.freecadcmd, why, supported = this_freecad()
        self.proc = None
        # doctor starts FreeCAD; if it hangs, stop it rather than leave it running
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._timed_out)

        lay = QtGui.QVBoxLayout(self)
        facts = _Facts()
        facts.add(_tr("FreeCAD"), self.version + ("" if supported else
                  "  (AnkusDrive supports FreeCAD 1.1.x and 26.3)"), supported)
        facts.add(_tr("freecadcmd"), self.freecadcmd or why, self.freecadcmd is not None)
        facts.add(_tr("ankusdrive"), self.exe or _tr("not found"), self.exe is not None)
        lay.addLayout(facts)

        if self.exe is None:
            lay.addWidget(QtGui.QLabel(_tr(
                "AnkusDrive is a separate program that an AI app starts; it runs FreeCAD "
                "in the background. Install it once from a terminal (needs pipx and "
                "Python 3.10 or newer), then press Check again:")))
            row = QtGui.QHBoxLayout()
            cmd = _mono(QtGui.QLineEdit(S.INSTALL_COMMAND))
            cmd.setReadOnly(True)
            row.addWidget(cmd)
            copy = QtGui.QPushButton(_tr("Copy"))
            copy.clicked.connect(lambda: _copy(S.INSTALL_COMMAND))
            row.addWidget(copy)
            lay.addLayout(row)
            link = QtGui.QLabel(f'<a href="{S.DOCS_URL}">{S.DOCS_URL}</a>')
            link.setOpenExternalLinks(True)
            lay.addWidget(link)

        self.output = _mono(QtGui.QPlainTextEdit())
        self.output.setObjectName("AnkusDrive_DoctorOutput")
        self.output.setReadOnly(True)
        self.output.setPlaceholderText(_tr(
            "`ankusdrive doctor` output appears here: each check, and the exact fix "
            "for anything missing."))
        lay.addWidget(self.output, 1)

        buttons = QtGui.QHBoxLayout()
        self.doctor_btn = QtGui.QPushButton(_tr("Run ankusdrive doctor"))
        self.doctor_btn.setEnabled(self.exe is not None)
        self.doctor_btn.clicked.connect(self.run_doctor)
        buttons.addWidget(self.doctor_btn)
        again = QtGui.QPushButton(_tr("Check again"))
        again.clicked.connect(self._again)
        buttons.addWidget(again)
        buttons.addStretch(1)
        close = QtGui.QPushButton(_tr("Close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        lay.addLayout(buttons)

        if self.exe is not None:
            QtCore.QTimer.singleShot(0, self.run_doctor)

    def _again(self):
        self.done(2)

    def _stop(self):
        """Kill a running check, so closing the dialog or Check again leaves nothing behind."""
        self.timer.stop()
        proc, self.proc = self.proc, None
        self._queue = []
        if proc is not None and proc.state() != QtCore.QProcess.NotRunning:
            proc.finished.disconnect()
            proc.errorOccurred.disconnect()
            proc.kill()
            proc.waitForFinished(2000)

    def done(self, result):
        self._stop()
        super().done(result)

    def _timed_out(self):
        if self.proc is None:
            return
        args = self._current
        self._stop()
        self._chunks.append(f"$ ankusdrive {' '.join(args)}\n" + _tr(
            "stopped after {} seconds with no result").format(DOCTOR_TIMEOUT_S))
        self.output.setPlainText("\n\n".join(self._chunks))
        self.doctor_btn.setEnabled(True)

    def run_doctor(self):
        if self.proc is not None:
            return
        self.output.setPlainText(_tr("Running ankusdrive --version and doctor..."))
        self.doctor_btn.setEnabled(False)
        self._chunks = []
        self._queue = [["--version"], ["doctor"]]
        self._next()

    def _next(self):
        if not self._queue:
            self.proc = None
            self.doctor_btn.setEnabled(True)
            return
        args = self._queue.pop(0)
        proc = QtCore.QProcess(self)
        env = QtCore.QProcessEnvironment()
        for k, v in S.child_env(self.freecadcmd).items():
            env.insert(k, v)
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        proc.finished.connect(lambda code, _status, a=args: self._finished(a, code))
        proc.errorOccurred.connect(lambda err, a=args: self._failed(a, err))
        self.proc = proc
        self._current = args
        self.output.setPlainText("\n\n".join(
            self._chunks + [f"$ ankusdrive {' '.join(args)}\n" + _tr("(running...)")]))
        self.timer.start(DOCTOR_TIMEOUT_S * 1000)
        proc.start(self.exe, args)

    def _finished(self, args, code):
        self.timer.stop()
        text = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace").strip()
        self._chunks.append(f"$ ankusdrive {' '.join(args)}\n{text}\n(exit {code})")
        self.output.setPlainText("\n\n".join(self._chunks))
        self._next()

    def _failed(self, args, err):
        if err == QtCore.QProcess.FailedToStart:
            self.timer.stop()
            self._chunks.append(f"$ ankusdrive {' '.join(args)}\ncould not start {self.exe}")
            self.output.setPlainText("\n\n".join(self._chunks))
            self.proc = None
            self.doctor_btn.setEnabled(True)


class ConnectAppDialog(QtGui.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AnkusDrive_ConnectAppDialog")
        self.setWindowTitle(_tr("Connect an AI app to AnkusDrive"))
        self.resize(760, 600)
        self.exe = S.find_executable()
        _version, self.freecadcmd, self.fc_note, _ok = this_freecad()

        lay = QtGui.QVBoxLayout(self)
        intro = QtGui.QLabel(_tr(
            "Your AI app starts AnkusDrive, and AnkusDrive drives FreeCAD in the "
            "background. Pick the app; the entry below points it at this FreeCAD."))
        intro.setWordWrap(True)
        lay.addWidget(intro)
        risk = QtGui.QLabel(_tr(S.PERMISSIONS_WARNING))
        risk.setObjectName("AnkusDrive_PermissionsWarning")
        risk.setWordWrap(True)
        risk.setStyleSheet("QLabel { color: #5D4037; background: #FFF3E0; "
                           "border: 1px solid #FFB74D; border-radius: 4px; padding: 6px; }")
        lay.addWidget(risk)
        if self.exe is None:
            warn = QtGui.QLabel(_tr(
                "ankusdrive was not found, so the entry uses the bare command name. "
                "Install it first (AnkusDrive > Check setup) for an entry with the "
                "full path, which GUI apps need."))
            warn.setWordWrap(True)
            warn.setStyleSheet("color: #C62828;")
            lay.addWidget(warn)
        if self.freecadcmd is None:
            note = QtGui.QLabel(self.fc_note)
            note.setWordWrap(True)
            lay.addWidget(note)

        row = QtGui.QHBoxLayout()
        row.addWidget(QtGui.QLabel(f"<b>{_tr('App')}</b>"))
        self.combo = QtGui.QComboBox()
        self.combo.setObjectName("AnkusDrive_ClientCombo")
        for key, c in S.CLIENTS.items():
            self.combo.addItem(c["label"], key)
        self.combo.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.combo, 1)
        lay.addLayout(row)

        self.where = QtGui.QLabel()
        self.where.setWordWrap(True)
        self.where.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        lay.addWidget(self.where)
        self.text = _mono(QtGui.QPlainTextEdit())
        self.text.setReadOnly(True)
        lay.addWidget(self.text, 1)
        self.status = QtGui.QLabel()
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        buttons = QtGui.QHBoxLayout()
        self.copy_btn = QtGui.QPushButton(_tr("Copy"))
        self.copy_btn.clicked.connect(lambda: _copy(self.text.toPlainText()))
        buttons.addWidget(self.copy_btn)
        self.apply_btn = QtGui.QPushButton()
        self.apply_btn.clicked.connect(self.apply)
        buttons.addWidget(self.apply_btn)
        buttons.addStretch(1)
        close = QtGui.QPushButton(_tr("Close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        lay.addLayout(buttons)
        self.refresh()

    def _exe_for_config(self):
        return self.exe or S.SERVER_NAME

    def client(self):
        return self.combo.itemData(self.combo.currentIndex())

    def refresh(self, *_):
        client = self.client()
        kind = S.CLIENTS[client]["kind"]
        self.status.setText("")
        self.status.setStyleSheet("")
        exe = self._exe_for_config()
        if kind == "command":
            self.where.setText(_tr("Run this once in a terminal (adds AnkusDrive for "
                                   "every project):"))
            self.text.setPlainText(S.claude_code_command(exe, self.freecadcmd))
            self.apply_btn.setText(_tr("Run it now"))
            claude = S.shutil.which("claude")
            self.apply_btn.setEnabled(bool(claude) and self.exe is not None)
            self.apply_btn.setToolTip("" if claude else _tr("claude was not found on PATH"))
            return
        path = S.config_path(client)
        self.text.setPlainText(S.snippet(exe, self.freecadcmd))
        self.apply_btn.setText(_tr("Add to config file"))
        if path is None:
            self.where.setText(_tr("This app has no release for this system. The entry "
                                   "is shown for reference:"))
            self.apply_btn.setEnabled(False)
            return
        exists = os.path.isfile(path)
        self.where.setText(_tr("Config file:") + f" {path}" + (
            "" if exists else _tr("  (not there yet; it will be created)")))
        self.apply_btn.setEnabled(self.exe is not None)
        self.apply_btn.setToolTip("" if self.exe else _tr("install AnkusDrive first"))

    def apply(self):
        client = self.client()
        label = S.CLIENTS[client]["label"]
        if S.CLIENTS[client]["kind"] == "command":
            argv = S.claude_code_argv(self.exe, self.freecadcmd)
            code, out = S.run_command(argv)
            replaced = removed = False
            if code != 0 and S.claude_code_already_added(out):
                # claude mcp add won't overwrite an entry; remove ours and add it again,
                # but only once the new entry's program is known to start
                if not (self.exe and os.access(self.exe, os.X_OK)):
                    out += "\n" + _tr("Kept the existing entry: {} can't be run.").format(self.exe)
                else:
                    rcode, rout = S.run_command(S.claude_code_remove_argv())
                    if rcode == 0:
                        removed = True
                        code, out = S.run_command(argv)
                        replaced = code == 0
                    else:
                        out += "\n" + rout
            if code == 0:
                msg = (_tr("Replaced the AnkusDrive entry in Claude Code.") if replaced
                       else _tr("Added AnkusDrive to Claude Code.")) + "\n" + (out or "")
                msg = msg.strip() + "\n" + _tr("Restart {} to load it.").format(label)
                self.status.setStyleSheet("color: #2E7D32;")
                self.status.setText(msg)
                FreeCAD.Console.PrintMessage(f"AnkusDrive: {msg}\n")
            else:
                msg = _tr("claude reported a problem:\n") + out
                if removed:
                    msg += "\n\n" + _tr(
                        "The earlier AnkusDrive entry was removed and the new one wasn't "
                        "added. To add it, run this in a terminal:") + "\n" + \
                        S.claude_code_command(self.exe, self.freecadcmd)
                self.status.setStyleSheet("color: #C62828;")
                self.status.setText(msg)
            return
        path = S.config_path(client)
        try:
            backup, replaced = S.write_config(path, self.exe, self.freecadcmd)
        except (S.ConfigError, OSError) as e:
            self.status.setText(_tr("Left the file unchanged: ") + str(e))
            self.status.setStyleSheet("color: #C62828;")
            return
        self.status.setStyleSheet("color: #2E7D32;")
        msg = (_tr("Replaced the AnkusDrive entry in ") if replaced
               else _tr("Added AnkusDrive to ")) + path
        if backup:
            msg += "\n" + _tr("The previous file is saved as ") + backup
        msg += "\n" + _tr("Restart {} to load it.").format(label)
        self.refresh()  # the file exists now; update the "not there yet" note
        self.status.setStyleSheet("color: #2E7D32;")
        self.status.setText(msg)
        FreeCAD.Console.PrintMessage(f"AnkusDrive: {msg}\n")


class CheckSetup:
    def GetResources(self):
        return {"Pixmap": icon("CheckSetup.svg"),
                "MenuText": _tr("Check setup"),
                "ToolTip": _tr("Find the AnkusDrive program and run `ankusdrive doctor` "
                               "against this FreeCAD")}

    def Activated(self):
        while CheckSetupDialog(_main_window()).exec() == 2:
            pass

    def IsActive(self):
        return True


class ConnectApp:
    def GetResources(self):
        return {"Pixmap": icon("ConnectApp.svg"),
                "MenuText": _tr("Connect an AI app"),
                "ToolTip": _tr("Add AnkusDrive to Claude Desktop, Claude Code or Cursor, "
                               "pointed at this FreeCAD")}

    def Activated(self):
        ConnectAppDialog(_main_window()).exec()

    def IsActive(self):
        return True


class OpenDocs:
    def GetResources(self):
        return {"Pixmap": icon("OpenDocs.svg"),
                "MenuText": _tr("AnkusDrive website"),
                "ToolTip": _tr("Open the AnkusDrive documentation in a browser")}

    def Activated(self):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(S.DOCS_URL))

    def IsActive(self):
        return True


COMMANDS = ["AnkusDrive_CheckSetup", "AnkusDrive_ConnectApp", "AnkusDrive_OpenDocs"]


def register():
    FreeCADGui.addCommand("AnkusDrive_CheckSetup", CheckSetup())
    FreeCADGui.addCommand("AnkusDrive_ConnectApp", ConnectApp())
    FreeCADGui.addCommand("AnkusDrive_OpenDocs", OpenDocs())
