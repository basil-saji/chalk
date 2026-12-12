from dataclasses import dataclass, field
from threading import Event, Thread
from time import monotonic


@dataclass
class Playback:
    started: Event = field(default_factory=Event)
    finished: Event = field(default_factory=Event)
    cancelled: Event = field(default_factory=Event)
    error: str = ""
    spoken: str = ""
    position: int | None = None


def voices():
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    try:
        return [(token.Id, token.GetDescription()) for token in Dispatch("SAPI.SpVoice").GetVoices()]
    finally:
        pythoncom.CoUninitialize()


def speak(text, voice_id="", rate=0, volume=100):
    job = Playback()
    Thread(target=_speak, args=(job, text, voice_id, rate, volume), daemon=True).start()
    return job


def _speak(job, text, voice_id, rate, volume):
    import pythoncom
    from win32com.client import Dispatch

    pythoncom.CoInitialize()
    try:
        voice = Dispatch("SAPI.SpVoice")
        for token in voice.GetVoices():
            if token.Id == voice_id:
                voice.Voice = token
                break
        voice.Rate = rate
        voice.Volume = volume
        if job.cancelled.is_set():
            return
        # Async plus IsNotXML. Waiting on SAPI, rather than estimating from word count,
        # keeps subsequent segments aligned with the audio device.
        stream = voice.Speak(text, 1 | 16)
        utf16 = text.encode("utf-16-le")
        while not voice.WaitUntilDone(0):
            if job.cancelled.wait(.015):
                voice.Speak("", 1 | 2 | 16)
                return
            status = voice.Status
            if status.CurrentStreamNumber == stream and status.RunningState == 2:
                job.started.set()
                completed = utf16[:2*max(0, status.InputWordPosition)].decode("utf-16-le", "ignore")
                job.position = len(completed)
                if len(completed) > len(job.spoken):
                    job.spoken = completed.rstrip()
        if not job.cancelled.is_set():
            job.started.set()
            job.spoken = text
    except Exception:
        job.error = "Windows SAPI could not play audio. Captions are enabled."
    finally:
        job.finished.set()
        pythoncom.CoUninitialize()


def recognizer():
    from win32com.client import Dispatch

    engine = Dispatch("SAPI.SpInprocRecognizer")
    # Use Microsoft's installed desktop recognizer, not the shared or cloud recognizer.
    token = next((t for t in engine.GetRecognizers()
                  if t.Id.rsplit("\\", 1)[-1].upper().startswith("MS-")), None)
    if token is None:
        raise RuntimeError("No offline Microsoft SAPI dictation recognizer is installed. "
                           "Install a Windows desktop speech language or type your question.")
    engine.Recognizer = token
    try:
        source = next(iter(engine.GetAudioInputs()), None)
    except Exception:
        source = None
    if source is None:
        raise RuntimeError("No SAPI microphone is available. Connect a microphone or type your question.")
    engine.AudioInput = source
    return engine


def dictation(released, cancelled, listening):
    import pythoncom
    from win32com.client import WithEvents

    fragments = []

    class RecognitionEvents:
        # COM uses the type library's event names.
        def OnRecognition(self, stream_number, stream_position, recognition_type, result):
            fragments.append(result.PhraseInfo.GetText())

    pythoncom.CoInitialize()
    try:
        engine = recognizer()
        context = engine.CreateRecoContext()
        handler = WithEvents(context, RecognitionEvents)
        context.EventInterests = 16  # SRERecognition
        grammar = context.CreateGrammar()
        grammar.DictationLoad()
        if cancelled.is_set() or released.is_set():
            return ""
        grammar.DictationSetState(1)
        engine.State = 1
        listening()
        limit = monotonic() + 35
        release_deadline = limit
        try:
            while not cancelled.is_set() and monotonic() < release_deadline:
                pythoncom.PumpWaitingMessages()
                if released.is_set() and release_deadline == limit:
                    engine.State = 0  # Stop microphone input and allow queued events to arrive.
                    release_deadline = min(limit-.001, monotonic()+.45)
                cancelled.wait(.02)
        finally:
            grammar.DictationSetState(0)
            engine.State = 3  # inactive with purge
            handler.close()
        return "" if cancelled.is_set() else " ".join(fragments)
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError("Windows SAPI could not start offline dictation. Check the desktop "
                           "speech language and microphone settings, or type your question.") from None
    finally:
        pythoncom.CoUninitialize()
