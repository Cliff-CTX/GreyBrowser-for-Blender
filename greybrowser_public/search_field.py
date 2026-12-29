"""Text selection and editing for the GPU browser search field."""

from bisect import bisect_left
import re

import blf


class SearchField:
    def __init__(self):
        self.focused = False
        self.dragging = False
        self.caret = self.anchor = 0
        self.offset = 0.0
        self.text_x = 0.0
        self.font = 11
        self.previous = []
        self.following = []

    def blur(self):
        self.focused = self.dragging = False
        self.offset = 0

    def selection(self, text):
        return sorted((min(self.anchor, len(text)), min(self.caret, len(text))))

    def width(self, text):
        blf.size(0, self.font)
        return blf.dimensions(0, text)[0]

    def index_at(self, text, x):
        position = x-self.text_x+self.offset
        if position <= 0:
            return 0
        index = bisect_left(range(len(text)+1), position, key=lambda offset: self.width(text[:offset]))
        if index < len(text)+1 and index > 0:
            before = self.width(text[:index-1])
            after = self.width(text[:index])
            return index if position-before > after-position else index-1
        return len(text)

    def click(self, text, x, extend=False):
        if not self.focused:
            self.previous.clear()
            self.following.clear()
            self.anchor = len(text)
        self.focused = self.dragging = True
        self.caret = self.index_at(text, x)
        if not extend:
            self.anchor = self.caret

    def replace(self, state, first, last, text):
        previous = state.search
        updated = (previous[:first] + text + previous[last:])[:512]
        if updated != previous:
            self.previous.append((previous, self.anchor, self.caret))
            del self.previous[:-32]
            self.following.clear()
            state.search = updated
        self.anchor = self.caret = min(first+len(text), len(updated))

    def clear(self, state):
        if not self.focused:
            self.previous.clear()
            self.following.clear()
            self.anchor = self.caret = len(state.search)
        self.replace(state, 0, len(state.search), "")
        self.focused = True
        self.dragging = False
        self.offset = 0

    @staticmethod
    def word_edge(text, cursor, forward):
        if forward:
            match = re.match(r"\s*\S*", text[cursor:])
            return cursor+len(match[0])
        match = re.search(r"\S*\s*$", text[:cursor])
        return match.start() if match else cursor

    def input(self, state, window_manager, event):
        text = state.search
        self.caret = min(self.caret, len(text))
        self.anchor = min(self.anchor, len(text))
        first, last = self.selection(text)
        shortcut = event.ctrl or event.oskey
        key = event.type
        if key in {"ESC", "RET", "NUMPAD_ENTER", "TAB"}:
            self.blur()
        elif shortcut and key == "A":
            self.anchor, self.caret = 0, len(text)
        elif shortcut and key in {"C", "X"}:
            if first != last:
                window_manager.clipboard = text[first:last]
                if key == "X":
                    self.replace(state, first, last, "")
        elif shortcut and key == "V":
            self.replace(state, first, last, " ".join(window_manager.clipboard.splitlines()))
        elif shortcut and key in {"Z", "Y"}:
            redo = key == "Y" or event.shift
            source, destination = (self.following, self.previous) if redo else (self.previous, self.following)
            if source:
                destination.append((text, self.anchor, self.caret))
                state.search, self.anchor, self.caret = source.pop()
        elif key in {"LEFT_ARROW", "RIGHT_ARROW", "HOME", "END"}:
            if key == "HOME":
                self.caret = 0
            elif key == "END":
                self.caret = len(text)
            elif not event.shift and first != last:
                self.caret = first if key == "LEFT_ARROW" else last
            elif shortcut:
                self.caret = self.word_edge(text, self.caret, key == "RIGHT_ARROW")
            else:
                self.caret = max(0, min(len(text), self.caret + (1 if key == "RIGHT_ARROW" else -1)))
            if not event.shift:
                self.anchor = self.caret
        elif key in {"BACK_SPACE", "DEL"}:
            if first == last:
                if key == "BACK_SPACE":
                    first = self.word_edge(text, first, False) if shortcut else max(0, first-1)
                else:
                    last = self.word_edge(text, last, True) if shortcut else min(len(text), last+1)
            self.replace(state, first, last, "")
        elif event.unicode and event.unicode.isprintable() and not shortcut:
            self.replace(state, first, last, event.unicode)
        else:
            return False
        return True
