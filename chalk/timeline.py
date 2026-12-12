from collections import deque
from dataclasses import replace
import re
from time import monotonic

from .diagnostics import visual_trace
from .execution import ExecutionOutcome

DEFER_DRAWING = object()


class Timeline:
    """A single clock drives visuals and advances only when the current speech is done."""

    def __init__(self, play, begin, update, finish, caption, record, idle, clock=monotonic,
                 unresolved=None, outcome=None, precheck=None):
        self.play = play
        self.begin = begin
        self.update = update
        self.finish = finish
        self.caption = caption
        self.record = record
        self.idle = idle
        self.clock = clock
        self.unresolved = unresolved
        self.outcome = outcome
        self.precheck = precheck
        self.pending = deque()
        self.segment = None
        self.playback = None
        self.started = None
        self.requested = 0
        self.running = []
        self.scheduled = []
        self.delayed = []
        self.deferred = []
        self.active = False
        self.streaming = False
        self.reported_error = ""
        self.interrupted = False

    def report(self, action, result, during_speech=False):
        if self.outcome:
            self.outcome(action, result)
            if during_speech and result.status == "failed" and self.playback and not self.interrupted:
                self.interrupted = True
                self.playback.cancelled.set()
                self.caption("Part of this visual couldn’t be shown.", "")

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
        for _, handle, _ in self.running:
            self.finish(handle, False)
        self.pending.clear()
        self.running.clear()
        self.scheduled.clear()
        self.delayed.clear()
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
                for action in self.deferred:
                    self.report(action, ExecutionOutcome("failed", "missing_endpoint"))
                self.deferred.clear()
                self.active = False
                self.idle()
                return
            self.segment = self.pending.popleft()
            self.interrupted = False
            if self.precheck:
                viable = []
                for action in self.segment.actions:
                    reason = self.precheck(action)
                    if reason:
                        self.report(action, ExecutionOutcome("failed", reason))
                    else:
                        viable.append(action)
                if len(viable) != len(self.segment.actions):
                    speech = "I can show part of this." if viable else "I couldn’t place that mark safely."
                    self.segment = replace(self.segment, speech=speech, actions=tuple(viable))
            self.requested = now
            self.playback = self.play(self.segment.speech)
            self.reported_error = ""
            self.caption(self.segment.speech, "")
        if self.started is None:
            ready = self.playback.started.is_set() or self.playback.finished.is_set()
            if not ready:
                if now-self.requested < 2:
                    return
                self.playback.cancelled.set()
                self.playback.error = "Windows SAPI audio startup timed out. Captions are enabled."
                self.caption(self.segment.speech, self.playback.error)
                self.reported_error = self.playback.error
            self.started = now
            self.scheduled = [(0, action) for action in self.deferred]
            for action in self.segment.actions:
                words = re.findall(r"\w+", action.anchor)
                match = re.search(r"\b" + r"\b[^\w]+\b".join(map(re.escape, words)) + r"\b",
                                  self.segment.speech, re.IGNORECASE) if words else None
                if words and not match:
                    visual_trace("anchor_unmatched", action)
                self.scheduled.append((match.start() if match else 0, action))
            self.deferred.clear()
            self.scheduled.sort(key=lambda entry: (entry[0], entry[1].tool == "connect"))
        elapsed = now-self.started
        fallback = bool(self.playback.error)
        position = self.playback.position
        if self.playback.finished.is_set() and not fallback:
            position = len(self.segment.speech)
        elif fallback or (position is None and self.playback.started.is_set() and elapsed >= .4):
            # Approximate the currently spoken phrase from caption pacing when SAPI is unavailable.
            words = list(re.finditer(r"\S+", self.segment.speech))
            position = words[min(len(words)-1, int(elapsed*3))].start() if words else 0
            if elapsed >= max(1.2, len(words)/3):
                position = len(self.segment.speech)
        while self.scheduled and self.scheduled[0][0] <= (position or 0):
            _, action = self.scheduled.pop(0)
            self.delayed.append((now+action.delay_ms/1000, action))
        due = [entry for entry in self.delayed if entry[0] <= now]
        self.delayed = [entry for entry in self.delayed if entry[0] > now]
        for _, action in due:
            handle = self.begin(action)
            if handle is DEFER_DRAWING:
                self.deferred.append(action)
            elif handle is not None:
                self.running.append((action, handle, now))
            elif action.tool != "set_surface":
                self.report(action, ExecutionOutcome("failed", "begin_failed"), during_speech=True)
        if self.deferred and self.running:
            deferred, self.deferred = self.deferred, []
            for action in deferred:
                handle = self.begin(action)
                if handle is DEFER_DRAWING:
                    self.deferred.append(action)
                elif handle is not None:
                    self.running.append((action, handle, now))
                else:
                    self.report(action, ExecutionOutcome("failed", "deferred_begin_failed"), during_speech=True)
        for action, handle, activated in self.running[:]:
            progress = min(1.0, (now-activated)*1000/max(1, action.duration))
            if progress >= 1:
                result = self.finish(handle, True)
                if result is not False:
                    self.running.remove((action, handle, activated))
                    self.report(action, result or ExecutionOutcome("committed"), during_speech=True)
            else:
                self.update(handle, progress)
        if not self.interrupted and self.playback.finished.is_set() and self.playback.error != self.reported_error:
            self.caption(self.segment.speech, self.playback.error)
            self.reported_error = self.playback.error
        using_captions = bool(self.playback.error)
        speech_done = (elapsed >= max(1.2, len(self.segment.speech.split())/3)
                       if using_captions else self.playback.finished.is_set())
        if speech_done and not self.running:
            if self.scheduled or self.delayed:
                return
            if self.interrupted:
                if self.playback.spoken:
                    self.record(self.playback.spoken, False)
            else:
                self.record(self.segment.speech, True)
            self.segment = self.playback = self.started = None
