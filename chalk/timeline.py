from collections import deque
from time import monotonic

DEFER_DRAWING = object()


class Timeline:
    """A single clock drives visuals and advances only when the current speech is done."""

    def __init__(self, play, begin, update, finish, caption, record, idle, clock=monotonic,
                 unresolved=None):
        self.play = play
        self.begin = begin
        self.update = update
        self.finish = finish
        self.caption = caption
        self.record = record
        self.idle = idle
        self.clock = clock
        self.unresolved = unresolved
        self.pending = deque()
        self.segment = None
        self.playback = None
        self.started = None
        self.requested = 0
        self.running = []
        self.deferred = []
        self.active = False
        self.streaming = False
        self.reported_error = ""

    def start(self, segments, streaming=False):
        self.stop()
        self.pending.extend(segments)
        self.active = True
        self.streaming = streaming

    def append(self, segment):
        self.pending.append(segment)

    def stop(self):
        if self.playback:
            self.playback.cancelled.set()
        if self.segment and self.started is not None and self.playback:
            heard = self.playback.spoken
            if self.playback.error:
                heard = self.segment.speech  # The full segment was displayed as a caption.
            if heard:
                self.record(heard, False)
        for _, handle in self.running:
            self.finish(handle, False)
        self.pending.clear()
        self.running.clear()
        self.deferred.clear()
        self.segment = self.playback = self.started = None
        self.active = False
        self.streaming = False

    def tick(self):
        if not self.active:
            return
        now = self.clock()
        if self.segment is None:
            if not self.pending:
                if self.streaming:
                    return
                if self.unresolved:
                    for action in self.deferred:
                        self.unresolved(action)
                self.deferred.clear()
                self.active = False
                self.idle()
                return
            self.segment = self.pending.popleft()
            self.requested = now
            self.playback = self.play(self.segment.speech)
            self.reported_error = ""
            self.caption(self.segment.speech, "")
        if self.started is None:
            ready = self.playback.started.is_set() or self.playback.finished.is_set()
            if not ready and now-self.requested < .35:
                return
            self.started = now
            actions, self.deferred = [*self.deferred, *self.segment.actions], []
            # A streamed step may introduce endpoints after it names a connection.
            actions.sort(key=lambda action: action.tool == "connect")
            for action in actions:
                handle = self.begin(action)
                if handle is DEFER_DRAWING:
                    self.deferred.append(action)
                elif handle is not None:
                    self.running.append((action, handle))
        elapsed = now-self.started
        for action, handle in self.running[:]:
            progress = min(1.0, elapsed*1000/max(1, action.duration))
            if progress >= 1:
                if self.finish(handle, True) is not False:
                    self.running.remove((action, handle))
            else:
                self.update(handle, progress)
        if self.playback.finished.is_set() and self.playback.error != self.reported_error:
            self.caption(self.segment.speech, self.playback.error)
            self.reported_error = self.playback.error
        if not self.playback.started.is_set() and not self.playback.finished.is_set() and (
                now-self.requested >= 4 and not self.playback.cancelled.is_set()):
            self.playback.cancelled.set()
            self.playback.error = "Windows SAPI audio startup timed out. Captions are enabled."
            self.caption(self.segment.speech, self.playback.error)
            self.reported_error = self.playback.error
        using_captions = bool(self.playback.error)
        speech_done = (elapsed >= max(1.2, len(self.segment.speech.split())/3)
                       if using_captions else self.playback.finished.is_set())
        if speech_done and not self.running:
            self.record(self.segment.speech, True)
            self.segment = self.playback = self.started = None
