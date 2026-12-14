# AnkusDrive companion workbench for FreeCAD.
# FreeCAD runs this file when it starts; the commands live in ankusdrive_wb_gui.


class AnkusDriveWorkbench(Workbench):  # noqa: F821 - FreeCAD provides Workbench
    """Find, check and connect AnkusDrive, the MCP server that lets an AI app drive
    FreeCAD. The server itself is a separate program (pipx install ankusdrive)."""

    import os as _os
    import ankusdrive_wb_setup as _setup

    MenuText = "AnkusDrive"
    ToolTip = "Connect AI apps to FreeCAD through the AnkusDrive MCP server"
    Icon = _os.path.join(_os.path.dirname(_setup.__file__), "Resources", "icons",
                         "AnkusDrive.svg")

    def Initialize(self):
        import ankusdrive_wb_gui as gui

        gui.register()
        self.appendToolbar("AnkusDrive", gui.COMMANDS)
        self.appendMenu("AnkusDrive", gui.COMMANDS)

    def Activated(self):
        pass

    def Deactivated(self):
        pass

    def GetClassName(self):
        return "Gui::PythonWorkbench"


Gui.addWorkbench(AnkusDriveWorkbench())  # noqa: F821 - FreeCAD provides Gui
