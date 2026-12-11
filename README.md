# Chalk

Chalk is a Windows desktop tutor. Ask about the screen by typing or holding the microphone button. Chalk can call out the relevant part of the screen while speaking or build a diagram on a whiteboard that stays available between questions.

## Install and start

Use Windows 10 version 2004 or later, or Windows 11, with 64-bit Python 3.12. Windows OCR needs a supported language installed in Windows. The microphone needs an offline Microsoft SAPI desktop dictation recognizer and an available input device.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
.\launch.cmd
```

1. Click the round **Chalk** icon to open the tool rail, or drag it out of the way. Use the speech-bubble icon to open the question panel. Each tool has a label on hover.
2. The default **Mock (offline)** provider checks drawing. Select a region to test an overlay mark, or submit without a selection to test the whiteboard.
3. For real tutoring, open **Settings → AI provider**, select **SubQ Savant** or **Gemini**, enter that provider’s API key, and save. The keys are stored separately in Windows Credential Manager. Use **Show** to reveal the selected key. If a key isn’t saved, Chalk checks `SUBQ_API_KEY` or `GEMINI_API_KEY` for the selected provider. [SubQ console](https://console.subq.ai/) · [Google AI Studio](https://aistudio.google.com/apikey)
4. Bring the study material to the foreground. Use **Pen** to circle something or **Region** to select it, then ask your question. Click the active tool again to return input to the underlying application. Asking also turns off drawing mode.
5. For speech input, hold the round microphone button, wait for the blue listening ring, speak, pause briefly, and release. If no local recognizer is available, Chalk displays the reason and typed questions remain available.
6. **Stop** cancels narration and unfinished drawing. Open **Whiteboard** to return to earlier work and scroll through it. Chalk adds space below when a lesson fills the board. Its toolbar supports moving objects, erasing, undo, redo, clearing, and full screen.

Chalk captures the source monitor on request. The selected online provider receives the screenshot, OCR, relevant ink and selection, board inventory, and recent conversation. SubQ can request one additional crop for finer detail. Local screen comparisons detect content changes. Screenshots stay in memory unless you explicitly save one through a diagnostic. Board objects and recent conversation are saved under the current Windows user with Qt settings.

## AI providers

Chalk uses the official Chat Completions endpoint `https://api.subq.ai/v1/chat/completions` and the pinned model `subq-savant-1.4`. The model chooses the explanation and drawing surface. Chalk shows the first caption as soon as a complete step arrives, then plays it with its drawings. If the initial stream has produced no step after seven seconds, Chalk starts one backup request and uses the first stream that produces a lesson. A first-step attempt ends after 30 seconds. SubQ generation time can vary. If the stream stops after teaching has begun, Chalk preserves the delivered steps and reports the interruption. [Chat Completions and images](https://docs.subq.ai/endpoints/chat-completions-api/)

Gemini uses `gemini-4-hydrogen` through Google’s OpenAI-compatible API. It streams the same structured lesson format for narration, screen annotations, and whiteboard actions. Gemini uses the supplied screenshot and OCR in one request at a time. Live inspection crops and parallel backup requests are available on SubQ. [Gemini API compatibility](https://ai.google.dev/gemini-api/docs/openai)

Screen targets use OCR IDs or validated image-relative boxes. During a line-by-line walkthrough, the current line stays highlighted for its spoken step. Marks expire individually when their target changes, or together when the foreground application changes. New code uses a monospaced block with its indentation preserved. On-screen code needs a sufficiently large blank region. Chalk opens the scrollable whiteboard when the screen has insufficient space. Whiteboard connections wait for named terminals to appear and route around component bodies where space permits.

Speech uses SAPI's asynchronous playback and completion signal. Vector actions start together with the short narration segment that describes them. Chalk uses phrase-level timing. If playback fails, timed captions keep the drawing sequence usable.

## Diagnostics

Chalk writes rotating local logs to `%LOCALAPPDATA%\Chalk\logs\chalk.log` from launch. Logs include request timing, SubQ completion reasons and token counts, the number of overlay and whiteboard actions, and reasons a drawing was skipped. They exclude keys, questions, transcripts, screenshots, OCR text, response bodies, and model reasoning text. Use **Settings → Diagnostics → Open log folder** to find them.

**Test provider connection** sends a small fixed request without study content, using the API key entered for the selected provider. The CLI connection check defaults to an unauthenticated SubQ probe. Add `--provider subq` or `--provider gemini` to check that provider with its configured key.

```powershell
.\launch.cmd --diagnose connection
.\launch.cmd --diagnose connection --provider gemini
.\launch.cmd --diagnose ui
.\launch.cmd --diagnose screen --output chalk-screen.png
.\launch.cmd --diagnose ai --image chalk-screen.png --question 'Highlight the capacitor sentence.'
.\launch.cmd --diagnose speech --output chalk-speech.wav
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The UI diagnostic opens a stable test sheet with a sentence, code, and a circuit symbol. It defaults to Mock. Select a region and submit a question to check the overlay, or use SubQ to test a live lesson. Click **Change source to test annotation expiry**, and use **Stop** mid-drawing to check interruption. The screenshot diagnostic writes PNG and OCR JSON when given `--output`. The speech diagnostic inventories the installed Windows recognizer and writes offline speech to a WAV.

For the opt-in native integration test, run on an unlocked desktop and keep the test window visible.

```powershell
$env:CHALK_TEST_DESKTOP = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

For an authenticated visual smoke test, use `--diagnose ai --provider gemini --image <fixture.png>` (or select `subq`) with an image of your choice. Try the desktop app on a PDF, a paused video, and a code editor. Confirm the requested text or component is the one marked. Test microphone input, interruption, scrolling, and switching apps.

## MVP limits

- A question uses one monitor. Screen grounding is best-effort, especially for small or ambiguous diagram elements. If Windows cannot exclude Chalk’s windows from capture, Chalk hides them for the initial screenshot and uses a capture mode without layered windows to verify overlay marks. The fallback omits live inspection crops.
- Local visual change detection is sampled. Video playback and other significant motion can expire screen marks. Capture-protected content depends on Windows capture behavior.
- Whiteboard notation uses Unicode math with a Windows math font. It supports editable vector positions and teacher transforms. Undo and redo are available within the running application.
- Offline dictation depends on the desktop SAPI recognizer installed for the current Windows user. Windows voice typing availability alone does not establish that a compatible recognizer is installed.
