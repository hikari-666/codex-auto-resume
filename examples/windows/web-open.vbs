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
    Dim stream, text, pattern, matches, token, request
    OpenExistingConsole = False
    Err.Clear
    Set stream = CreateObject("ADODB.Stream")
    stream.Type = 2
    stream.Charset = "utf-8"
    stream.Open
    stream.LoadFromFile logPath
    If Err.Number <> 0 Then
        stream.Close
        Exit Function
    End If
    text = stream.ReadText
    stream.Close
    Set pattern = New RegExp
    ' Keep VBS source ASCII; the credential marker in the UTF-8 log is Chinese.
    pattern.Pattern = "^" & ChrW(&H8FDE) & ChrW(&H63A5) & ChrW(&H51ED) & ChrW(&H636E) & ChrW(&HFF1A) & "([A-Za-z0-9_-]+)\r?$"
    pattern.Multiline = True
    pattern.Global = True
    Set matches = pattern.Execute(text)
    If Err.Number <> 0 Then Exit Function
    If matches.Count = 0 Then Exit Function
    token = matches(matches.Count - 1).SubMatches(0)
    Set request = CreateObject("WinHttp.WinHttpRequest.5.1")
    request.SetTimeouts 100, 150, 150, 300
    request.SetProxy 1
    request.Open "GET", baseUrl & "api/health", False
    request.Option(6) = False
    request.SetAutoLogonPolicy 2
    request.SetRequestHeader "X-Resume-Token", token
    If Err.Number <> 0 Then Exit Function
    request.Send
    If Err.Number <> 0 Then Exit Function
    If request.Status <> 200 Then Exit Function
    If request.ResponseText <> "{""service"": ""codex-auto-resume""}" Then Exit Function
    shell.Run baseUrl & "#token=" & token, 1, False
    OpenExistingConsole = (Err.Number = 0)
End Function
