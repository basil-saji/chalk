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
3. For real tutoring, open **Settings → AI provider**, select **SubQ Savant** or **Gemini**, enter that provider’s API key, and save. The Gemini model selector offers **Gemini 4 Hydrogen** and **Gemini 3.5 Flash-Lite**. The keys are stored separately in Windows Credential Manager. Use **Show** to reveal the selected key. If a key isn’t saved, Chalk checks `SUBQ_API_KEY` or `GEMINI_API_KEY` for the selected provider. [SubQ console](https://console.subq.ai/) · [Google AI Studio](https://aistudio.google.com/apikey)
4. Bring the study material to the foreground. Use **Pen** to circle something or **Region** to select it, then ask your question. Click the active tool again to return input to the underlying application. Asking also turns off drawing mode.
5. For speech input, hold the round microphone button, wait for the blue listening ring, speak, pause briefly, and release. If no local recognizer is available, Chalk displays the reason and typed questions remain available.
6. **Stop** cancels narration and unfinished drawing. Open **Whiteboard** to return to earlier work and scroll through it. Chalk adds space below when a lesson fills the board. Its toolbar supports moving objects, erasing, undo, redo, clearing, and full screen.

Chalk prepares screen context locally while you type or hold the microphone. Submission always takes a fresh capture. A persistent Windows OCR worker reuses the processed screenshot and encoded media when pixels, language and monitor geometry match exactly. The selected provider receives the screenshot and relevant OCR, ink, board objects and conversation. A suitable region selection includes a close-up in the first request. SubQ and Gemini 3.5 Flash-Lite can each request one crop when one was not already supplied. Screenshots stay in memory unless you explicitly save one through a diagnostic. Board objects and recent conversation are saved under the current Windows user with Qt settings.

## AI providers

Chalk uses the official Chat Completions endpoint `https://api.subq.ai/v1/chat/completions` and the pinned model `subq-savant-1.4`. The model chooses the explanation and drawing surface. Chalk plays the first complete step while subsequent steps stream in. If the initial SubQ stream has produced no step after seven seconds, Chalk can start one backup request. A first-step attempt ends after 30 seconds. All inspection, retry, backup and correction calls share four request slots and a 42-second turn deadline. Provider streams use pooled, verified HTTPS. Stopping cancels local playback and interrupts active stream sockets. [Chat Completions and images](https://docs.subq.ai/endpoints/chat-completions-api/)

Gemini 3.5 Flash-Lite uses Google’s native streaming GenerateContent API with `MINIMAL` thinking, inline images and typed JSON drawing parameters. It can request a crop through its structured response. Chalk validates the region and sends a fresh screenshot crop if the source is still valid. Gemini 4 Hydrogen uses the OpenAI-compatible interface. SubQ uses its function-calling interface for crops. [Gemini 3.5 Flash-Lite](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite) · [Thinking levels](https://ai.google.dev/gemini-api/docs/thinking) · [GenerateContent](https://ai.google.dev/api/generate-content) · [Structured output](https://ai.google.dev/gemini-api/docs/structured-output) · [Function calling](https://ai.google.dev/gemini-api/docs/function-calling)

The overlay and whiteboard share a vector renderer. Screen marks use OCR IDs, unique OCR quotes or validated image-relative geometry tied to a capture. Chalk uses `[left, top, right, bottom]` internally and converts boxes explicitly tagged as Google `[top, left, bottom, right]`. SubQ receives a square viewport so media pixels and normalized coordinates use the same scales. During a line-by-line walkthrough, the current line stays highlighted for its spoken step. Marks expire individually when their region changes, or together when the foreground application changes. New code uses a monospaced block with its indentation preserved. On-screen code needs a sufficiently large blank region. Chalk opens the scrollable whiteboard when the screen has insufficient space.

The tutor can build editable circuits, logic diagrams, flowcharts, state machines, timing diagrams and function graphs from named elements, connections and numeric data. The native compiler places components on the canvas and routes wires through named terminals. It validates declared closed loops, deterministic FSM transitions and clock-division relationships when the model supplies the required structured details. The teaching controller checks the actual committed scene and reports partial or failed visuals. It can request a targeted correction within the remaining turn budget. An execution status of complete means the planned items were placed. It does not certify the electrical or educational correctness of every generated plan.

Speech uses SAPI's asynchronous playback, reported word positions and completion signal. The timeline starts each mark at its spoken anchor when SAPI reports progress. Caption pacing supplies a fallback. Stopping a lesson cancels audio, pending marks and unfinished previews together.

### Diagram renderers

- **Schemdraw** was evaluated for its circuits, gates and timing symbols. Chalk uses native vectors to keep named terminals, scene IDs and progressive drawing in one model. A future Schemdraw adapter would need to convert its segments to individually editable scene objects. [Electronics and logic](https://schemdraw.readthedocs.io/en/stable/elements/logic.html) · [Timing diagrams](https://schemdraw.readthedocs.io/en/stable/elements/timing.html)
- **Graphviz** suits larger directed graphs that need hierarchical layout. The current bounded layout runs within Chalk and avoids an extra Windows executable. [Graphviz dot](https://graphviz.org/docs/layouts/dot/)
- **Mermaid** can describe flowcharts and state diagrams. Its rendered output would need translation back to Chalk’s objects and timed actions. **Excalidraw** is a React editor worth considering for a separate whiteboard frontend. [Mermaid diagrams](https://mermaid.js.org/syntax/stateDiagram.html) · [Excalidraw SDK](https://docs.excalidraw.com/docs/@excalidraw/excalidraw/installation)

## Diagnostics

Chalk writes rotating local logs to `%LOCALAPPDATA%\Chalk\logs\chalk.log` from launch. Logs include request timing, completion reasons and available token counts, drawing totals, and reasons a drawing was skipped. Start with `--visual-debug` or set `CHALK_VISUAL_DEBUG=1` to trace parsed actions, sanitised coordinates, grounding failures, Win32 promotion, rendering and expiry. Logs exclude keys, questions, transcripts, screenshots, OCR text, response bodies, and model reasoning text. Use **Settings → Diagnostics → Open log folder** to find them.

**Test provider connection** sends a small fixed request without study content, using the API key entered for the selected provider. The CLI connection check defaults to an unauthenticated SubQ probe. Add `--provider subq` or `--provider gemini` to check that provider with its configured key.

```powershell
.\launch.cmd --diagnose connection
.\launch.cmd --diagnose connection --provider gemini
.\launch.cmd --diagnose connection --provider gemini --gemini-model gemini-3.5-flash-lite
.\launch.cmd --diagnose ui
.\launch.cmd --diagnose visuals --visual-debug --output chalk-visuals.json
.\launch.cmd --diagnose benchmark --output chalk-benchmark.json
.\launch.cmd --diagnose screen --output chalk-screen.png
.\launch.cmd --diagnose ai --image chalk-screen.png --question 'Highlight the capacitor sentence.'
.\launch.cmd --diagnose speech --output chalk-speech.wav
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The UI diagnostic opens a stable test sheet with a sentence, code, and a circuit symbol. It defaults to Mock. Select a region and submit a question to check the overlay. Click **Change source to test annotation expiry**, and use **Stop** mid-drawing to check interruption. The offline visual diagnostic runs the renderer and scene edits on both surfaces with simulated speech boundaries. With `--output` it saves a JSON report and two PNG renders. The screenshot diagnostic optionally saves PNG and OCR JSON. The speech diagnostic inventories installed SAPI capabilities and writes a WAV.

The benchmark sends the same synthetic screenshot and questions to both configured providers. Add `--provider subq` or `--provider gemini` to run one. It records the first segment, first QPainter render, action validation, target overlap, simple diagram structure checks, follow-up edits and reported token usage. Rendering timings exclude SAPI playback and Windows screen composition. The benchmark uses provider credits and never captures your desktop.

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
