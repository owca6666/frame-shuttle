"""The transfer list: runs jobs one at a time, and shows what's waiting, finished or failed."""
import os
import posixpath
import queue
import shutil

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout)

from .engine import Cancelled, Job, human

WAITING, ACTIVE, DONE, FAILED, CANCELLED = "waiting", "active", "done", "failed", "cancelled"


class Transfers(QFrame):
    changed = Signal()
    finished = Signal(object)  # Job

    def __init__(self, frame, bridge, explain):
        super().__init__(objectName="card")
        self.frame, self.bridge, self.explain = frame, bridge, explain
        self.jobs, self.job, self.message = [], None, ""
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._tick)

        self.list = QListWidget()
        self.list.setAccessibleName("Transfers")
        self.list.setFixedHeight(130)
        self.list.currentRowChanged.connect(lambda _: self._buttons())
        self.up = QPushButton("Move up", clicked=lambda: self.move_(-1))
        self.down = QPushButton("Move down", clicked=lambda: self.move_(1))
        self.again = QPushButton("Retry", clicked=self.retry)
        self.drop = QPushButton("Cancel", clicked=self.remove)
        self.clear = QPushButton("Clear finished", clicked=self.clear_finished)
        self.stop_all = QPushButton("Cancel all", clicked=self.stop)
        row = QHBoxLayout()
        row.addWidget(QLabel("<b>Transfers</b>"))
        row.addStretch(1)
        for b in (self.up, self.down, self.again, self.drop, self.clear, self.stop_all):
            row.addWidget(b)
        box = QVBoxLayout(self)
        box.addLayout(row)
        box.addWidget(self.list)
        self._show()

    # ---- the queue ----
    def add(self, direction, sources, dest, label=None, on_conflict=None, on_file=None, temp=None, kind=""):
        job = Job(self.frame, direction, sources, dest, on_conflict=on_conflict or self.ask_conflict, on_file=on_file)
        first = sources[0].name if direction == "down" else os.path.basename(os.path.normpath(sources[0]))
        more = f" and {len(sources) - 1} more" if len(sources) > 1 else ""
        job.label = label or f"{first or sources[0]}{more}"
        job.state, job.note, job.current = WAITING, "", ""
        job.temp, job.kind = temp, kind
        job.stalls, job.last = 0, -1

        def progress(done, total, name):  # read by the timer, so fast transfers don't flood the UI
            job.current = name
        job.on_progress = progress
        self.jobs.append(job)
        self._show()
        self.next()
        return job

    def unfinished(self):
        return [j for j in self.jobs if j.state in (WAITING, ACTIVE)]

    def next(self):
        if self.job or not self.frame.connected:
            return
        job = next((j for j in self.jobs if j.state == WAITING), None)
        if not job:
            return
        self.job, job.state, job.note = job, ACTIVE, ""
        transport = self.frame.transport
        self.timer.start()
        self._show()

        def ok(_):
            count = "1 file" if job.files == 1 else f"{job.files} files"
            end(DONE, f"Sent {count} to the headset" if job.direction == "up" else f"Saved {count} to this PC")

        def failed(e):
            if isinstance(e, Cancelled):
                return end(CANCELLED, "Cancelled")
            if job.lost:
                # Going round in circles without moving any data means it isn't the connection.
                job.stalls = job.stalls + 1 if job.done <= job.last else 0
                job.last = max(job.done, job.last)
                if self.frame.transport is transport:
                    self.frame.close()  # also covers a dead link that hasn't been noticed yet
                if job.stalls < 3:
                    return end(WAITING, "Interrupted. It will carry on when the headset reconnects.")
                self.bridge.run(job.abandon, lambda _: None, lambda _: None)
            end(FAILED, self.explain(e))

        def end(state, note):
            self.timer.stop()
            self.job, job.state, job.note = None, state, note
            self.message = f"“{job.label}” failed: {note}" if state == FAILED else note
            if state == DONE:
                self._tidy(job)
            self._show()
            self.finished.emit(job)
            self.next()
        self.bridge.run(job.run, ok, failed)

    def headset_changed(self):
        """Never continue a transfer on a different headset from the one it was meant for."""
        for job in self.unfinished():
            if job.headset != self.frame.fingerprint:
                self._give_up(job, "This was for a different headset")
        self._show()

    def _give_up(self, job, note="Cancelled"):
        if job is self.job:
            job.cancel.set()
        else:
            job.state, job.note = CANCELLED, note
            if self.frame.connected:
                self.bridge.run(job.abandon, lambda _: None, lambda _: None)
            else:
                job.abandon()  # quick: just notes what to clean up next time

    @staticmethod
    def _tidy(job):
        if job.temp:
            shutil.rmtree(job.temp, ignore_errors=True)

    # ---- buttons ----
    def picked(self):
        row = self.list.currentRow()
        return self.jobs[row] if 0 <= row < len(self.jobs) else None

    def _swap(self, job, step):
        """Index of the waiting job to trade places with, or None."""
        i = self.jobs.index(job) + step
        while 0 <= i < len(self.jobs):
            if self.jobs[i].state == WAITING:
                return i
            i += step

    def move_(self, step):
        job = self.picked()
        if job and job.state == WAITING and (j := self._swap(job, step)) is not None:
            i = self.jobs.index(job)
            self.jobs[i], self.jobs[j] = self.jobs[j], self.jobs[i]
            self._show()
            self.list.setCurrentRow(j)

    def retry(self):
        job = self.picked()
        if job and self._can_retry(job):
            job.cancel.clear()
            job.state, job.note, job.stalls, job.last = WAITING, "", 0, -1
            self._show()
            self.next()

    def _can_retry(self, job):
        return job.state in (FAILED, CANCELLED) and job.headset == self.frame.fingerprint

    def remove(self):
        job = self.picked()
        if not job:
            return
        if job.state in (WAITING, ACTIVE):
            self._give_up(job)
        else:
            self._tidy(job)
            self.jobs.remove(job)
        self._show()

    def clear_finished(self):
        for job in [j for j in self.jobs if j.state not in (WAITING, ACTIVE)]:
            self._tidy(job)
            self.jobs.remove(job)
        self._show()

    def cancel_current(self):
        if self.job:
            self.job.cancel.set()

    def stop(self):
        for job in self.unfinished():
            self._give_up(job)
        self._show()

    def tidy_all(self):
        for job in self.jobs:
            self._tidy(job)

    # ---- display ----
    def _text(self, job):
        arrow = "↑" if job.direction == "up" else "↓"
        where = posixpath.basename(job.dest) or "/" if job.direction == "up" else os.path.basename(
            os.path.normpath(job.dest)) or str(job.dest)
        if job.state == ACTIVE:
            state = f"{human(job.done)} of {human(job.total)}" if job.total else "Preparing…"
        else:
            state = job.note or "Waiting"
        return f"{arrow}  {job.label}  →  {where}      {state}"

    def _show(self):
        row = self.list.currentRow()
        self.list.blockSignals(True)
        self.list.clear()
        for job in self.jobs:
            item = QListWidgetItem(self._text(job))
            item.setToolTip(job.note)
            self.list.addItem(item)
        self.list.setCurrentRow(min(row, len(self.jobs) - 1))
        self.list.blockSignals(False)
        self._buttons()
        self.changed.emit()

    def _buttons(self):
        job = self.picked()
        waiting = bool(job and job.state == WAITING)
        self.up.setEnabled(waiting and self._swap(job, -1) is not None)
        self.down.setEnabled(waiting and self._swap(job, 1) is not None)
        self.again.setEnabled(bool(job and self._can_retry(job)))
        self.drop.setEnabled(bool(job))
        self.drop.setText("Remove" if job and job.state not in (WAITING, ACTIVE) else "Cancel")
        self.clear.setEnabled(any(j.state not in (WAITING, ACTIVE) for j in self.jobs))
        self.stop_all.setEnabled(bool(self.unfinished()))

    def _tick(self):
        if self.job:
            self.list.item(self.jobs.index(self.job)).setText(self._text(self.job))
            self.changed.emit()

    def ask_conflict(self, names):
        """Called on a worker thread; waits for the answer from the UI thread."""
        answer = queue.Queue()

        def ask():
            what = f"“{names[0]}” already exists" if len(names) == 1 else f"{len(names)} items already exist"
            box = QMessageBox(QMessageBox.Question, "Already there",
                              f"{what} in that folder. Folders that already exist are merged.", parent=self.window())
            replace = box.addButton("Replace", QMessageBox.DestructiveRole)
            both = box.addButton("Keep both", QMessageBox.AcceptRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(both)
            box.exec()
            answer.put({replace: "replace", both: "both"}.get(box.clickedButton(), "cancel"))
        self.bridge.call.emit(ask)
        return answer.get()
