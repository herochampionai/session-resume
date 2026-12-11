# Terminal Resume

A Windows PowerShell menu for local AI CLI sessions. It runs manually and
doesn't install a startup task or start any CLI until you select a session.

From the repository root:

```powershell
pwsh -NoProfile -File .\terminal-resume\resume-on-boot.ps1
```

- The main view shows up to four sessions per source. Kilo includes all projects.
- **T** shows sessions active today, using the computer's local date.
- **S** opens a source picker with up to 20 sessions for the selected CLI.
- A session number resumes only that session. **R** refreshes the list.
- **V**, then a session number, opens a local UTF-8 transcript in Notepad
  without resuming anything. Exports are written under
  `%LOCALAPPDATA%\Terminal Resume\Transcripts`. They contain saved conversation
  text and recorded tool events. Binary attachments and internal metadata are
  omitted. Transcripts can still contain private data; review them before sharing.

Sources are AGY (Antigravity), Claude, Codex/Codex 2/Codex 3,
OpenCode/OpenCode 2/OpenCode 3, and Kilo. Extra profiles use their installed
session stores and launcher names. The menu doesn't install or configure
profiles. Sources with unavailable CLIs or stores may have no sessions.

Run the fixture tests without opening a terminal session or using real transcripts:

```powershell
pwsh -NoProfile -File .\terminal-resume\Test-TerminalResume.ps1
```
