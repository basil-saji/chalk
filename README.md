# Chalk

**Your screen. Your classroom. Your personal teacher.**

Chalk is a screen-aware AI tutor for Windows. Ask a question by voice or text while studying a PDF, presentation, or lecture. Chalk uses what’s visible on your screen to answer, highlight a passage, circle a detail, or build a diagram on an interactive whiteboard. Its narration and drawing stay in sync.

## Why Chalk?

When you study on your own, getting unstuck can mean switching apps, copying context, and figuring out how a text explanation relates to the material in front of you. Chalk brings guidance to the screen you’re already using, so you can ask about a specific detail and see the explanation take shape beside it.

## Quick start

Use **Windows 10 version 2004 or later, or Windows 11**, with **64-bit Python 3.12**. Install a supported Windows language for OCR. Push-to-talk requires a local Microsoft SAPI desktop dictation recognizer and a microphone.

```powershell
git clone https://github.com/basil-saji/chalk.git
cd chalk
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
.\launch.cmd
```

Run the installer again after pulling an update that changes dependencies. It installs into the repository’s `.venv`.

1. Launch Chalk and click the round button to open the toolbar. Drag it out of the way if needed.
2. Try the default **Mock (offline)** provider. Select a region and submit any question to test an overlay mark. Submit without a selection to test the whiteboard.
3. To use an online tutor, open **Settings → AI provider**, select a provider and model, then save its key. Open **Diagnostics** in Settings to check the connection.
4. Bring your study material to the foreground. Use **Pen** to circle a detail, **Region** to select it, or type a question directly. For speech input, hold the microphone button, speak after the listening ring appears, and release to submit.
5. Use **Stop** to interrupt speech and unfinished drawing. Open **Whiteboard** to revisit existing work, edit objects, undo changes, or enter full screen.

Try asking “Highlight this sentence and explain it,” “What does the component I circled do?”, or “Draw a timing diagram showing a clock and its divide-by-two output.”

## Providers and API keys

Chalk uses a **Bring Your Own Key Model (BYOK)** for online tutoring. Set up a key with your chosen provider, then add it under **Settings → AI provider**. The offline Mock provider is available without a key.

| Provider | Models | Setup |
| --- | --- | --- |
| Mock | Offline drawing diagnostic | No account or key |
| Gemini | Gemini 3.5 Flash-Lite or Gemini 4 Hydrogen | [Google AI Studio key](https://aistudio.google.com/apikey) |
| SubQ Savant | `subq-savant-1.4` | [SubQ console](https://console.subq.ai/) |

Chalk stores keys separately in Windows Credential Manager. If the selected provider has no saved key, Chalk checks `GEMINI_API_KEY` or `SUBQ_API_KEY` in the launch environment.

## How Chalk works

- **Screen context.** Chalk prepares screenshots and Windows OCR locally while you type or speak, then captures the source again on submission. It reuses cached work when pixels, monitor geometry, and language match. A selected region can be sent as an enlarged crop.
- **Drawing and speech.** The screen overlay and whiteboard use the same vector renderer. Chalk grounds marks in OCR or screenshot coordinates, plays drawing actions at spoken cues, and hides screen marks when their target changes. The whiteboard supports code blocks, equations, circuits, flowcharts, state machines, waveforms, and function graphs.
- **Streaming and recovery.** Teaching steps can begin while later steps are still arriving. Chalk checks whether planned visual actions reached the scene, retries eligible failures within a shared request budget, and reports incomplete visuals. A complete visual status confirms placement of the planned objects. Diagram correctness depends on the model and the checks supported by the selected tool.

### Privacy and limits

When you submit an online question, the selected provider receives a screenshot of the source monitor, relevant OCR and annotations, and related conversation and board context. SubQ and Gemini 3.5 Flash-Lite can request a fresh close-up when one was not already supplied. Mock runs locally. Screenshots stay in local memory unless you export them through a diagnostic, and recent conversation and whiteboard content are saved under your Windows profile.

Chalk uses one source monitor per question. Precise localization is harder for small or ambiguous objects. Paused video and static pages provide more stable targets. Windows capture protection or exclusion limitations can restrict screenshots and live crops. If an offline dictation recognizer is unavailable, you can still type your questions.

## Take a demo screenshot

Quit any running Chalk instance, then launch it with `.\launch.cmd --demo-capture`.
Wait for the drawing you want to capture, then press **Win + Shift + S**. Use
`.\launch.cmd --diagnose ui --demo-capture` for an offline demo with sample study
material. The option makes the floating controls, annotations, and whiteboard
capturable for that session. Close Chalk and launch normally to restore its usual
screen capture exclusions.

## Diagnostics and development

```powershell
# Offline visual checks
.\launch.cmd --diagnose ui
.\launch.cmd --diagnose visuals --output chalk-visuals.json

# Provider connection and speech checks
.\launch.cmd --diagnose connection --provider gemini --gemini-model gemini-3.5-flash-lite
.\launch.cmd --diagnose speech --output chalk-speech.wav

# Live benchmark using a synthetic study sheet
.\launch.cmd --diagnose benchmark --output chalk-benchmark.json

# Include native desktop tests on an unlocked Windows session
$env:CHALK_TEST_DESKTOP = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The offline visual probe exercises both drawing surfaces and can export a JSON report and PNG renders. The benchmark uses configured provider credits and a synthetic screenshot. Its timings cover provider response through QPainter rendering and exclude audio playback and desktop composition.

Open **Settings → Diagnostics → Open log folder** to find the rotating log at `%LOCALAPPDATA%\Chalk\logs\chalk.log`. Use `--visual-debug` to add sanitized drawing traces. The log excludes credentials, raw screenshots, questions, transcripts, and model response bodies.
