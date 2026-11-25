# NOVA for Windows

**A free, open-source voice assistant for Windows — in Bangla and English.**
Say **"Nova"** and talk. Nova opens apps and websites, reads your files and drives, checks Gmail and Google Calendar,
calls and messages through your phone (Phone Link), reads the news with sources, writes notes and Notion pages,
helps you study (PDFs, MCQ tests, past questions) and runs your own learning **Projects** (e.g. a 30-day English
speaking coach) — and remembers where you left off.

Developed by **[Manik Hossain](https://manikhossain.in/)**. Android version: [nova-android](https://github.com/procoder-manik/nova-android).

---

## ⬇️ Download (one click)

| | |
|---|---|
| **[Download Nova-Setup.zip](https://github.com/procoder-manik/nova-for-windows/releases/latest/download/Nova-Setup.zip)** | Full installer. Extract → double-click **Install Nova.bat** |
| **[Download Install-Nova-Online.bat](https://github.com/procoder-manik/nova-for-windows/releases/latest/download/Install-Nova-Online.bat)** | Tiny one-file installer: downloads the latest Nova and installs it |

Then:
1. Get a **free Gemini API key** at https://aistudio.google.com/apikey
2. Nova opens by itself → **Settings (⚙)** → paste the key → Save.
3. Say **"Nova"** (or press **Ctrl + Alt + N**) and start talking.

Windows may show *"Windows protected your PC"* because the installer isn't code-signed: click **More info → Run anyway**.

**Requirements:** Windows 10/11 (64-bit), microphone, internet. The installer sets up Python 3.12 automatically if needed (~300 MB total).

## ✨ Features
- 🎙️ Wake word **"Nova"** (offline), hotkey, "Stop" to interrupt; listens only to the voice close to the mic
- ⏱️ Stays awake for a time you choose (5–90 s) after your last word, then sleeps until you call it again
- 🗣️ Natural voice (male/female), Bangla + English, emotions, remembers your preferences
- 🖥️ Opens any app, website, YouTube; reads files, folders, drives and pen drives; sees your screen when asked
- ✉️ Gmail and 📅 Google Calendar; ☎️ calls / WhatsApp through Phone Link
- 📰 Bangladesh and world news with sources; 📝 notes in Notion or Documents\Nova Notes
- 📚 Study mentor: PDFs, summaries, daily MCQ tests, BCS / bank past-question analysis
- 📘 **Projects:** your own instructions + PDFs/links per subject; Nova follows them and saves progress (day, what's next)

## 🧹 Uninstall
Run **Uninstall Nova.bat** from the zip. You can keep or delete your memory and settings.

## 🛠 For developers
`app/nova.py` (engine: Gemini Live audio, tools, dashboard server), `app/ui/index.html` (dashboard), `app/projects.py`,
`app/study.py`, `app/pc_tools.py`, `app/notion_tools.py`. Every push to `main` builds a new release automatically.

## 💬 Support
Found a problem or want a feature? WhatsApp the developer from Nova's **ⓘ About** panel.
If Nova helps you, you can buy the developer a coffee (bKash / Nagad / Rocket, also in ⓘ About). Thank you!

License: MIT
