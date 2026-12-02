Option Explicit
Dim shell, files, script, powershell, command, logPath, baseUrl
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
script = files.BuildPath(files.GetParentFolderName(WScript.ScriptFullName), "web-control.ps1")
logPath = shell.ExpandEnvironmentStrings("%USERPROFILE%") & "\.codex-auto-resume\web-console.log"
baseUrl = "http://127.0.0.1:8765/"
If OpenExistingConsole(shell, logPath, baseUrl) Then WScript.Quit 0
powershell = shell.ExpandEnvironmentStrings("%SystemRoot%") & "\System32\WindowsPowerShell\v1.0\powershell.exe"
command = """" & powershell & """ -NoLogo -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File """ & script & """ -Open"
WScript.Quit shell.Run(command, 0, True)

Function OpenExistingConsole(shell, logPath, baseUrl)
    On Error Resume Next
    Dim input, text, pattern, matches, token, request, attempt, complete
    OpenExistingConsole = False
    Err.Clear
    ' FSO can share the active log with its writer; ADODB.LoadFromFile cannot.
    Set input = files.OpenTextFile(logPath, 1)
    If Err.Number <> 0 Then Exit Function
    text = input.ReadAll
    input.Close
    Set pattern = New RegExp
    pattern.Pattern = "^Resume-Token: ([A-Za-z0-9_-]+)\r?$"
    pattern.Multiline = True
    pattern.Global = True
    Set matches = pattern.Execute(text)
    If Err.Number <> 0 Then Exit Function
    If matches.Count = 0 Then Exit Function
    token = matches(matches.Count - 1).SubMatches(0)
    Set request = CreateObject("WinHttp.WinHttpRequest.5.1")
    request.SetTimeouts 100, 150, 150, 300
    request.SetProxy 1
    request.Open "GET", baseUrl & "api/health", True
    request.Option(6) = False
    request.SetAutoLogonPolicy 2
    request.SetRequestHeader "X-Resume-Token", token
    If Err.Number <> 0 Then Exit Function
    request.Send
    If Err.Number <> 0 Then Exit Function
    ' Bound the whole probe; WaitForResponse rounds fractional seconds to zero.
    For attempt = 1 To 30
        complete = request.WaitForResponse(0)
        If Err.Number <> 0 Then Exit Function
        If complete Then Exit For
        WScript.Sleep 10
    Next
    If Not complete Then
        request.Abort
        Exit Function
    End If
    If Err.Number <> 0 Then Exit Function
    If request.Status <> 200 Then Exit Function
    If request.ResponseText <> "{""service"": ""codex-auto-resume""}" Then Exit Function
    shell.Run baseUrl & "#token=" & token, 1, False
    OpenExistingConsole = (Err.Number = 0)
End Function
