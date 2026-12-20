Option Explicit
Dim shell, fso, rootDir, pythonw, cmd
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = rootDir & "\.venv\Scripts\pythonw.exe"
shell.CurrentDirectory = rootDir
cmd = Chr(34) & pythonw & Chr(34) & " -m src.main"
shell.Run cmd, 0, False
