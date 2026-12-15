import re
import unicodedata

from src.config import settings

# Two-byte escapes, and CSI sequences (ESC [ params intermediates final).
ANSI_ESCAPE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
# Text from an ESC to the end that a later chunk could still complete.
_ANSI_PREFIX = re.compile(r'\x1B(?:\[[0-?]*[ -/]*)?\Z')
# Removing one sequence can splice a stray ESC onto the text after it
# ("\x1b\x1b[0m[31m" -> "\x1b[31m"), and 8-bit C1 controls (\x9b is CSI) are
# not matched at all. So every control character except newline and tab is
# dropped afterwards; no sequence can be built without one.
_CONTROLS = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]')
# A real CSI sequence is a few bytes. Anything held back longer is not one.
_MAX_PENDING = 64


def _strip_terminal_codes(text: str) -> str:
    return _CONTROLS.sub('', ANSI_ESCAPE.sub('', text))


class SanitizationError(Exception):
    pass

class InputSanitizer:
    # Categories to strip: Control (Cc), Format (Cf), Surrogate (Cs), Private Use (Co)
    STRIP_CATEGORIES = {'Cc', 'Cf', 'Cs', 'Co'}
    
    # Explicit blocklist for dangerous invisible chars
    DANGEROUS_CHARS = {
        '\u200b', '\u200c', '\u200d', '\u200e', '\u200f',
        '\u202a', '\u202b', '\u202c', '\u202d', '\u202e', '\ufeff',
    }

    @classmethod
    def sanitize(cls, raw_input: str) -> tuple[str, list[str]]:
        """
        Cleans input and returns (clean_text, list_of_tokens).
        Raises SanitizationError if input is too long.
        """
        if not isinstance(raw_input, str):
            raise SanitizationError("Input must be a string")

        # 1. Raw Length Check
        if len(raw_input) > settings.MAX_RAW_LENGTH:
            raise SanitizationError("Raw input too long")

        # 2. Unicode Normalization (NFKC)
        text = unicodedata.normalize('NFKC', raw_input)

        # 3. Strip Dangerous Characters
        cleaned_chars = []
        for char in text:
            cat = unicodedata.category(char)
            if cat in cls.STRIP_CATEGORIES:
                continue
            if char in cls.DANGEROUS_CHARS:
                continue
            if char.isprintable() or char in [' ', '\n', '\t']:
                cleaned_chars.append(char)
        
        text = "".join(cleaned_chars)

        # 4. Whitespace Normalization
        text = re.sub(r'\s+', ' ', text).strip()

        # 5. Post-Sanitization Length Check
        if len(text) > settings.MAX_INPUT_LENGTH:
             raise SanitizationError("Sanitized input too long")

        # 6. Tokenization (Simple split for P1 exact matching)
        tokens = text.lower().split()

        return text, tokens

    @classmethod
    def sanitize_output(cls, model_output: str) -> str:
        """Strips ANSI escape codes from AI output to prevent terminal hacks."""
        if not isinstance(model_output, str):
            return ""
        return _strip_terminal_codes(model_output)


class StreamingOutputSanitizer:
    """
    sanitize_output() for a reply that arrives in pieces, with the surrounding
    whitespace trimmed. An escape sequence split across chunks is held back
    until it is complete, so the joined output equals
    sanitize_output(full_text).strip() however the text was chunked - except
    that an escape left unterminated at the very end is never passed on.
    Whatever is still held back when the reply ends is simply not emitted.
    """

    def __init__(self):
        self._pending = ""   # raw tail that may be the start of an escape sequence
        self._space = ""     # trailing whitespace, emitted only if more text follows
        self._started = False

    def feed(self, chunk: str) -> str:
        text = self._pending + chunk
        esc = text.rfind("\x1b")
        if esc != -1 and len(text) - esc <= _MAX_PENDING and _ANSI_PREFIX.match(text, esc):
            text, self._pending = text[:esc], text[esc:]
        else:
            self._pending = ""
        return self._trim(_strip_terminal_codes(text))

    def _trim(self, text: str) -> str:
        if not self._started:
            text = text.lstrip()
            if not text:
                return ""
            self._started = True
        body = text.rstrip()
        if not body:
            self._space += text
            return ""
        out, self._space = self._space + body, text[len(body):]
        return out