Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = baseDir

pyw = ""
If fso.FileExists(baseDir & "\.venv\Scripts\pythonw.exe") Then
    pyw = """" & baseDir & "\.venv\Scripts\pythonw.exe"""
ElseIf fso.FileExists(baseDir & "\venv\Scripts\pythonw.exe") Then
    pyw = """" & baseDir & "\venv\Scripts\pythonw.exe"""
Else
    pyw = "pythonw"
End If

shell.Run pyw & " """ & baseDir & "\src\Assistant-hud.py""", 0, False
