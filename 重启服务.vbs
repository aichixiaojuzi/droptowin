' DropToWin - restart the background service (double-click me)
'
' Thin launcher: the real work is `droptowin.py --restart`, which stops the
' old watchdog + service and starts the watchdog again. Keeping the logic in
' Python means it can be logged and tested; this file only finds Python.
'
' NOTE 1: keep this file pure ASCII - WSH reads .vbs as ANSI (GBK on Chinese
'         Windows); non-ASCII bytes can swallow quotes and break compilation.
' NOTE 2: keep CRLF line endings (.gitattributes pins them).

Dim fso, sh, base, tools, scr, py
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")

base  = fso.GetParentFolderName(WScript.ScriptFullName)
tools = base & "\_tools"
scr   = tools & "\droptowin.py"

If Not fso.FileExists(scr) Then
    MsgBox "droptowin.py was not found:" & vbCrLf & scr & vbCrLf & vbCrLf & _
           "Unzip the whole package again and keep the folder structure.", 16, "DropToWin"
    WScript.Quit 1
End If

py = FindPython()
If py = "" Then
    MsgBox "Python not found." & vbCrLf & vbCrLf & _
           "Install Python 3.10+ and tick ""Add Python to PATH""." & vbCrLf & _
           "https://www.python.org/downloads/", 16, "DropToWin"
    WScript.Quit 1
End If

On Error Resume Next
sh.Run """" & py & """ """ & scr & """ --restart", 0, False
If Err.Number <> 0 Then
    MsgBox "Could not restart the service:" & vbCrLf & Err.Description, 16, "DropToWin"
End If


' Look for pythonw.exe: per-user install first, then machine-wide folders,
' then PATH. Highest version number wins (Python314 beats Python39).
Function FindPython()
    Dim roots, i, best, bestPath
    best = -1
    bestPath = ""

    roots = Array( _
        sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python", _
        sh.ExpandEnvironmentStrings("%PROGRAMFILES%"), _
        sh.ExpandEnvironmentStrings("%PROGRAMFILES(X86)%"), _
        "C:\" _
    )
    For i = 0 To UBound(roots)
        ScanDir roots(i), best, bestPath
    Next

    If bestPath <> "" Then
        FindPython = bestPath
    Else
        FindPython = "pythonw.exe"
    End If
End Function

Sub ScanDir(folder, best, bestPath)
    Dim f, n, v
    On Error Resume Next
    If folder = "" Then Exit Sub
    If Not fso.FolderExists(folder) Then Exit Sub
    For Each f In fso.GetFolder(folder).SubFolders
        If LCase(Left(f.Name, 6)) = "python" Then
            If fso.FileExists(f.Path & "\pythonw.exe") Then
                n = Mid(f.Name, 7)
                If IsNumeric(n) Then
                    v = CLng(n)
                    If v > best Then
                        best = v
                        bestPath = f.Path & "\pythonw.exe"
                    End If
                End If
            End If
        End If
    Next
End Sub
